"""Hybrid retrieval: FTS5 (BM25) + separated sqlite-vec KNNs + RRF + calibrated FQN/type/co-change graph."""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from iacorrect.db import sanitize_fts_query
from iacorrect.embeddings import pack_vector
from iacorrect.ltr import (
    FeatureContext,
    LtrModel,
    build_feature_context,
    extract_features,
    predict,
    tokenize_query,
)
from iacorrect.protocols import EmbedderProtocol


def resolve_allowed_roles(
    include_tests: bool, include_docs: bool, roles: tuple[str, ...] | None
) -> tuple[str, ...]:
    """Résout le jeu de rôles ``file_role`` autorisé pour une recherche.

    Défaut : ``code`` seul. ``--include-tests`` ajoute ``test``, ``--include-docs``
    ajoute ``doc`` (``--all-roles`` pose les deux). Un tuple ``roles`` explicite
    court-circuite le calcul (appelants internes : analyzer, benchmark, tests).
    """
    if roles is not None:
        return roles
    allowed = ["code"]
    if include_tests:
        allowed.append("test")
    if include_docs:
        allowed.append("doc")
    return tuple(allowed)


@dataclass
class RetrievalHit:
    file_path: str
    score: float
    sources: list[str] = field(default_factory=list)
    symbol_id: int | None = None
    symbol_name: str = ""
    parent_name: str = ""
    signature: str = ""
    start_line: int = 1
    end_line: int = 1
    symbol_type: str = ""
    project: str = ""
    # Raw best cosine similarity (1 - distance) across vector KNN hits for this
    # file; None when the file was only reached lexically or via the graph.
    vector_similarity: float | None = None
    # True when the file changed on disk after it was indexed (line spans and
    # content may be outdated). Set by annotate_staleness() after retrieval.
    stale: bool = False
    # Lot F3 : provenance multi-corpus. ``corpus`` = slug du corpus externe
    # d'origine (vide pour les hits du projet de code) ; ``source_url`` = URL
    # ``source`` du frontmatter YAML (table ``doc_meta``), quand disponible.
    corpus: str = ""
    source_url: str = ""


def annotate_staleness(conn: sqlite3.Connection, hits: list[RetrievalHit], repo_dir: Path) -> int:
    """Flag hits whose file no longer matches the indexed snapshot.

    Compares the file-level ``content_hash`` stored in the index against the
    hash of the current on-disk content, using the exact same computation as
    the extractor (``sha256_text(read_text_robust(path))``). A hit is marked
    ``stale`` when the file was modified, deleted, or is absent from the index
    — i.e. its stored line spans can no longer be trusted. Returns the number
    of stale hits. Best-effort and read-only: a file that cannot be read is
    treated as stale rather than raising.
    """
    from iacorrect.extractors import read_text_robust, sha256_text

    current_hashes: dict[str, str | None] = {}
    stale_count = 0
    for hit in hits:
        fp = hit.file_path
        row = conn.execute("SELECT content_hash FROM files WHERE path = ?", (fp,)).fetchone()
        if row is None:
            # Not indexed at all (e.g. added after the last run): spans untrustworthy.
            hit.stale = True
            stale_count += 1
            continue
        if fp not in current_hashes:
            full = repo_dir / fp
            try:
                current_hashes[fp] = sha256_text(read_text_robust(full)) if full.is_file() else None
            except OSError:
                current_hashes[fp] = None
        current = current_hashes[fp]
        hit.stale = current is None or current != row["content_hash"]
        if hit.stale:
            stale_count += 1
    return stale_count


class HybridRetriever:
    """Combines FTS5 (symbols, files, UI/literals), separated vec_symbols/vec_summaries, RRF, and calibrated graph."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        embedder: EmbedderProtocol | None = None,
        ltr_model: LtrModel | None = None,
        ltr_pool: int = 50,
    ) -> None:
        self.conn = conn
        self.embedder = embedder
        self._ltr = ltr_model
        self._ltr_pool = ltr_pool
        self._ltr_ctx: FeatureContext | None = None
        self._fqn_to_files: dict[str, list[str]] | None = None
        self._simple_to_files: dict[str, list[str]] | None = None
        self._pkg_to_files: dict[str, list[str]] | None = None
        self._cochange_deg_cache: dict[str, int] = {}
        self._type_deg_cache: dict[str, int] = {}

    def _ensure_ltr_ctx(self) -> FeatureContext:
        """Contexte de features LTR construit une seule fois par instance."""
        if self._ltr_ctx is None:
            self._ltr_ctx = build_feature_context(self.conn)
        return self._ltr_ctx

    def _ensure_type_maps(self) -> None:
        if self._fqn_to_files is not None:
            return
        fqn_map: dict[str, list[str]] = {}
        simple_map: dict[str, list[str]] = {}
        pkg_map: dict[str, list[str]] = {}

        for r in self.conn.execute(
            """
            SELECT s.file_path, s.name, f.package_name
            FROM symbols s
            JOIN files f ON f.path = s.file_path
            WHERE s.symbol_type IN ('class', 'vue_component', 'js_class', 'py_class', 'rs_struct', 'rs_enum', 'rs_trait', 'rs_union', 'go_struct', 'go_interface', 'go_type', 'cs_class', 'cs_interface', 'cs_struct', 'cs_record', 'cs_enum', 'ex_module', 'cpp_class', 'cpp_struct', 'cpp_union', 'cpp_enum', 'cpp_namespace', 'prisma_model', 'prisma_enum')
            """
        ):
            fp = r["file_path"]
            name = r["name"]
            pkg = r["package_name"] or ""
            simple_map.setdefault(name, []).append(fp)
            if pkg:
                fqn_map.setdefault(f"{pkg}.{name}", []).append(fp)
                pkg_map.setdefault(pkg, []).append(fp)

        self._fqn_to_files = fqn_map
        self._simple_to_files = simple_map
        self._pkg_to_files = pkg_map

    def _allowed_roles(
        self, include_tests: bool, include_docs: bool, roles: tuple[str, ...] | None
    ) -> tuple[str, ...]:
        return resolve_allowed_roles(include_tests, include_docs, roles)

    def _cochange_degree(self, file_path: str) -> int:
        if file_path not in self._cochange_deg_cache:
            deg = self.conn.execute(
                "SELECT COUNT(*) FROM co_changes WHERE file_a = ? OR file_b = ?",
                (file_path, file_path),
            ).fetchone()[0]
            self._cochange_deg_cache[file_path] = int(deg)
        return self._cochange_deg_cache[file_path]

    def _type_degree(self, file_path: str) -> int:
        if file_path not in self._type_deg_cache:
            deg = self.conn.execute(
                "SELECT COUNT(*) FROM type_relations WHERE file_path = ?",
                (file_path,),
            ).fetchone()[0]
            self._type_deg_cache[file_path] = int(deg)
        return self._type_deg_cache[file_path]

    def _fts_symbol_search(
        self,
        query: str,
        limit: int,
        roles: tuple[str, ...],
        prebuilt_fts: bool = False,
    ) -> list[dict]:
        fts_q = query if prebuilt_fts else sanitize_fts_query(query, max_terms=28)
        if not fts_q:
            return []
        ph = ",".join("?" for _ in roles)
        rows = self.conn.execute(
            f"""
            SELECT
                s.id AS symbol_id,
                s.file_path,
                s.parent_name,
                s.name,
                s.symbol_type,
                s.signature,
                s.start_line,
                s.end_line,
                bm25(fts_symbols, 0.0, 2.0, 6.0, 10.0, 4.0, 3.0, 1.0, 5.0) AS bm25_score
            FROM fts_symbols
            JOIN symbols s ON s.id = fts_symbols.symbol_id
            JOIN files f ON f.path = s.file_path
            WHERE fts_symbols MATCH ? AND f.file_role IN ({ph})
            ORDER BY bm25_score ASC
            LIMIT ?
            """,
            (fts_q, *roles, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def _fts_files_search(
        self,
        query: str,
        limit: int,
        roles: tuple[str, ...],
        prebuilt_fts: bool = False,
    ) -> list[dict]:
        fts_q = query if prebuilt_fts else sanitize_fts_query(query, max_terms=24)
        if not fts_q:
            return []
        ph = ",".join("?" for _ in roles)
        rows = self.conn.execute(
            f"""
            SELECT
                ff.file_path,
                bm25(fts_files, 2.0, 1.0, 5.0, 3.0) AS bm25_score
            FROM fts_files ff
            JOIN files f ON f.path = ff.file_path
            WHERE fts_files MATCH ? AND f.file_role IN ({ph})
            ORDER BY bm25_score ASC
            LIMIT ?
            """,
            (fts_q, *roles, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def _fts_ui_search(
        self,
        query: str,
        limit: int,
        roles: tuple[str, ...],
        prebuilt_fts: bool = False,
    ) -> list[dict]:
        fts_q = query if prebuilt_fts else sanitize_fts_query(query, max_terms=16)
        if not fts_q:
            return []
        ph = ",".join("?" for _ in roles)
        rows = self.conn.execute(
            f"""
            SELECT
                u.file_path,
                bm25(fts_ui, 1.0, 0.0, 2.0, 5.0) AS bm25_score
            FROM fts_ui u
            JOIN files f ON f.path = u.file_path
            WHERE fts_ui MATCH ? AND f.file_role IN ({ph})
            ORDER BY bm25_score ASC
            LIMIT ?
            """,
            (fts_q, *roles, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def _require_embedder(self) -> EmbedderProtocol:
        """Embedder obligatoire pour les canaux vectoriels uniquement (P2-10).

        Les outils granulaires 100 % SQL (``find_references``,
        ``find_implementations``, squelettes, ``ui_strings``) peuvent être
        construits sans embedder — gain de démarrage pour les agents.
        """
        if self.embedder is None:
            raise RuntimeError(
                "embedder absent : cette recherche vectorielle nécessite un embedder ; "
                "les chemins FTS5/SQL purs (find_references, find_implementations, "
                "skeleton, ui_strings) restent disponibles sans lui."
            )
        return self.embedder

    def _vector_symbol_search(self, query: str, k: int, roles: tuple[str, ...]) -> list[dict]:
        role_set = set(roles)
        total_vecs = self.conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'symbol'"
        ).fetchone()[0]
        if total_vecs == 0:
            return []
        embedder = self._require_embedder()
        q_vec = pack_vector(embedder.embed_query(query))

        results: list[dict] = []
        for mult in (3, 8):
            fetch_k = min(total_vecs, k * mult)
            raw_rows = self.conn.execute(
                """
                SELECT item_id, ref_id, file_path, distance
                FROM vec_symbols
                WHERE embedding MATCH ? AND k = ?
                ORDER BY distance ASC
                """,
                (q_vec, fetch_k),
            ).fetchall()

            file_roles: dict[str, str] = {}
            paths = list({r["file_path"] for r in raw_rows})
            if paths:
                ph = ",".join("?" for _ in paths)
                for fr in self.conn.execute(
                    f"SELECT path, file_role FROM files WHERE path IN ({ph})", paths
                ):
                    file_roles[fr["path"]] = fr["file_role"]

            results = []
            sym_ids_needed: list[int] = []
            for r in raw_rows:
                fpath = r["file_path"]
                if file_roles.get(fpath) not in role_set:
                    continue
                sid = int(r["ref_id"])
                sym_ids_needed.append(sid)
                results.append(
                    {
                        "file_path": fpath,
                        "distance": r["distance"],
                        "symbol_id": sid,
                        "symbol_name": "",
                        "symbol_type": "",
                        "parent_name": "",
                        "signature": "",
                        "start_line": 1,
                        "end_line": 1,
                    }
                )
                if len(results) >= k:
                    break

            if sym_ids_needed:
                ph = ",".join("?" for _ in sym_ids_needed)
                sym_map = {
                    s["id"]: s
                    for s in self.conn.execute(
                        f"SELECT id, parent_name, name, symbol_type, signature, start_line, end_line FROM symbols WHERE id IN ({ph})",
                        sym_ids_needed,
                    )
                }
                for item in results:
                    sym = sym_map.get(item["symbol_id"])
                    if sym:
                        item["symbol_name"] = sym["name"]
                        item["symbol_type"] = sym["symbol_type"]
                        item["parent_name"] = sym["parent_name"] or ""
                        item["signature"] = sym["signature"] or ""
                        item["start_line"] = sym["start_line"] or 1
                        item["end_line"] = sym["end_line"] or 1

            if len(results) >= k or fetch_k >= total_vecs:
                break

        return results

    def _vector_summary_search(self, query: str, k: int, roles: tuple[str, ...]) -> list[dict]:
        total_sums = self.conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'file_summary'"
        ).fetchone()[0]
        if total_sums == 0:
            return []
        embedder = self._require_embedder()
        q_vec = pack_vector(embedder.embed_query(query))
        fetch_k = min(total_sums, k * 2)
        raw_rows = self.conn.execute(
            """
            SELECT file_path, distance
            FROM vec_summaries
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance ASC
            """,
            (q_vec, fetch_k),
        ).fetchall()
        paths = list({r["file_path"] for r in raw_rows})
        file_roles: dict[str, str] = {}
        if paths:
            ph = ",".join("?" for _ in paths)
            for fr in self.conn.execute(
                f"SELECT path, file_role FROM files WHERE path IN ({ph})", paths
            ):
                file_roles[fr["path"]] = fr["file_role"]
        role_set = set(roles)
        out: list[dict] = []
        for r in raw_rows:
            fp = r["file_path"]
            if file_roles.get(fp) in role_set:
                out.append({"file_path": fp, "distance": r["distance"]})
                if len(out) >= k:
                    break
        return out

    #: A single commit may contribute at most this many files to the intent
    #: channel — huge commits (version bumps, mass refactors) are noise.
    _MAX_COMMIT_FILES = 50

    def _commit_intent_search(
        self,
        query: str,
        k: int,
        roles: tuple[str, ...],
        exclude_commit: str | None = None,
    ) -> list[dict]:
        """Files touched by past commits whose *message* matches the query intent.

        Embeds the query, KNN-searches ``vec_commits``, then expands the top
        commits through ``commit_files`` (restricted to indexed files of the
        allowed roles), keeping the best distance per file. ``exclude_commit``
        implements leave-one-out for the benchmark: the case's own commit
        would otherwise be a trivial self-match (the query *is* its message).
        """
        total = self.conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'commit'"
        ).fetchone()[0]
        if total == 0:
            return []
        embedder = self._require_embedder()
        q_vec = pack_vector(embedder.embed_query(query))
        fetch_k = min(total, max(k * 4, 20))
        rows = self.conn.execute(
            """
            SELECT ref_id, distance
            FROM vec_commits
            WHERE embedding MATCH ? AND k = ?
            ORDER BY distance ASC
            """,
            (q_vec, fetch_k),
        ).fetchall()

        role_set = set(roles)
        msg_cache: dict[str, str] = {}
        best: dict[str, dict] = {}
        for rank, r in enumerate(rows, start=1):
            chash = r["ref_id"]
            if exclude_commit is not None and chash == exclude_commit:
                continue
            file_rows = self.conn.execute(
                """
                SELECT cf.file_path, f.file_role
                FROM commit_files cf
                JOIN files f ON f.path = cf.file_path
                WHERE cf.commit_hash = ?
                """,
                (chash,),
            ).fetchall()
            if not file_rows or len(file_rows) > self._MAX_COMMIT_FILES:
                continue
            if chash not in msg_cache:
                mrow = self.conn.execute(
                    "SELECT message FROM commits WHERE hash = ?", (chash,)
                ).fetchone()
                msg_cache[chash] = mrow["message"] if mrow else ""
            for fr in file_rows:
                fp = fr["file_path"]
                if fr["file_role"] not in role_set:
                    continue
                cur = best.get(fp)
                if cur is None or r["distance"] < cur["distance"]:
                    best[fp] = {
                        "file_path": fp,
                        "distance": r["distance"],
                        "commit_hash": chash,
                        "commit_message": msg_cache[chash],
                        "commit_rank": rank,
                    }
        out = sorted(best.values(), key=lambda h: (h["distance"], h["commit_rank"]))
        return out[:k]

    def _graph_neighbors(
        self,
        seed_files: list[str],
        roles: tuple[str, ...],
        cochange_override: dict[str, list[tuple[str, int]]] | None = None,
    ) -> list[tuple[str, float, str]]:
        """Calibrated graph bonus (<= 0.004) allowing mutual reinforcement among seeds too."""
        self._ensure_type_maps()
        assert self._fqn_to_files is not None
        assert self._simple_to_files is not None
        assert self._pkg_to_files is not None

        role_set = set(roles)
        ph_roles = ",".join("?" for _ in roles)
        best_bonus: dict[str, tuple[float, str]] = {}

        def consider(nb: str, raw_bonus: float, src: str, degree: int) -> None:
            penalized = min(0.004, raw_bonus / math.log2(2.0 + max(0, degree)))
            prev = best_bonus.get(nb)
            if prev is None or penalized > prev[0]:
                best_bonus[nb] = (penalized, src)

        for seed_idx, seed_fp in enumerate(seed_files, start=1):
            decay = 1.0 / (1.0 + 0.25 * (seed_idx - 1))

            # 1. Co-changes (calibrated to RRF spread)
            if cochange_override is not None:
                for nb, weight in cochange_override.get(seed_fp, [])[:5]:
                    if weight >= 2:
                        f_row = self.conn.execute(
                            "SELECT file_role FROM files WHERE path = ?", (nb,)
                        ).fetchone()
                        if f_row and f_row["file_role"] in role_set:
                            consider(
                                nb,
                                0.0025 * decay * min(weight, 4),
                                "co_change",
                                degree=len(cochange_override.get(nb, [])),
                            )
            else:
                co_rows = self.conn.execute(
                    f"""
                    SELECT
                        CASE WHEN c.file_a = ? THEN c.file_b ELSE c.file_a END AS neighbor,
                        c.weight
                    FROM co_changes c
                    JOIN files f ON f.path = (CASE WHEN c.file_a = ? THEN c.file_b ELSE c.file_a END)
                    WHERE (c.file_a = ? OR c.file_b = ?)
                      AND c.weight >= 2
                      AND f.file_role IN ({ph_roles})
                    ORDER BY c.weight DESC
                    LIMIT 5
                    """,
                    (seed_fp, seed_fp, seed_fp, seed_fp, *roles),
                ).fetchall()
                for cr in co_rows:
                    nb = cr["neighbor"]
                    consider(
                        nb,
                        0.0025 * decay * min(int(cr["weight"]), 4),
                        "co_change",
                        degree=self._cochange_degree(nb),
                    )

            # 2. FQN imports
            imp_rows = self.conn.execute(
                "SELECT imported_symbol FROM file_imports WHERE file_path = ?",
                (seed_fp,),
            ).fetchall()
            imp_deg = len(imp_rows)
            for ir in imp_rows:
                imp = ir["imported_symbol"]
                if imp.endswith(".*"):
                    pkg = imp[:-2]
                    for target_fp in self._pkg_to_files.get(pkg, [])[:4]:
                        if target_fp != seed_fp:
                            consider(target_fp, 0.0018 * decay, "import_graph", degree=imp_deg)
                elif imp in self._fqn_to_files:
                    for target_fp in self._fqn_to_files[imp]:
                        if target_fp != seed_fp:
                            consider(target_fp, 0.0028 * decay, "import_graph", degree=1)
                else:
                    cls_name = imp.split(".")[-1]
                    cands = self._simple_to_files.get(cls_name, [])
                    if len(cands) == 1 and cands[0] != seed_fp:
                        consider(cands[0], 0.0022 * decay, "import_graph", degree=1)

            # 3. Same-package & bidirectional type_relations
            seed_pkg_row = self.conn.execute(
                "SELECT package_name FROM files WHERE path = ?", (seed_fp,)
            ).fetchone()
            seed_pkg = seed_pkg_row["package_name"] if seed_pkg_row else ""
            seed_classes = [
                r["name"]
                for r in self.conn.execute(
                    "SELECT name FROM symbols WHERE file_path = ? AND symbol_type IN ('class', 'rs_struct', 'rs_enum', 'rs_trait', 'rs_union', 'go_struct', 'go_interface', 'go_type', 'cs_class', 'cs_interface', 'cs_struct', 'cs_record', 'cs_enum', 'ex_module', 'cpp_class', 'cpp_struct', 'cpp_union', 'cpp_enum', 'cpp_namespace', 'prisma_model', 'prisma_enum')",
                    (seed_fp,),
                )
            ]
            for tr in self.conn.execute(
                "SELECT target_type, target_fqn, relation FROM type_relations WHERE file_path = ?",
                (seed_fp,),
            ):
                tname = tr["target_type"]
                tfqn = tr["target_fqn"] or ""
                # Résolution la plus précise d'abord : FQN résolu à
                # l'extraction (Java `calls`), puis même paquet, puis nom
                # simple (≤2 candidats) sinon.
                targets = (
                    (self._fqn_to_files.get(tfqn) if tfqn else None)
                    or self._fqn_to_files.get(f"{seed_pkg}.{tname}")
                    or (
                        self._simple_to_files.get(tname)
                        if len(self._simple_to_files.get(tname, [])) <= 2
                        else []
                    )
                )
                # `calls` (invocation) est un signal d'accouplement plus fort que
                # `uses_type` (simple mention du type).
                bonus = 0.0036 if tr["relation"] == "calls" else 0.0032
                for tfp in targets or []:
                    if tfp != seed_fp:
                        consider(tfp, bonus * decay, "type_graph", degree=self._type_degree(tfp))

            for cname in seed_classes:
                for tr in self.conn.execute(
                    f"""
                    SELECT DISTINCT t.file_path
                    FROM type_relations t
                    JOIN files f ON f.path = t.file_path
                    WHERE t.target_type = ? AND f.file_role IN ({ph_roles})
                    LIMIT 6
                    """,
                    (cname, *roles),
                ):
                    tfp = tr["file_path"]
                    if tfp != seed_fp:
                        consider(tfp, 0.0036 * decay, "type_graph", degree=self._type_degree(tfp))

            # 4. 2-hop type graph: uses_type -> interface/base -> implements/extends
            for tr in self.conn.execute(
                "SELECT DISTINCT target_type FROM type_relations WHERE file_path = ? AND relation = 'uses_type'",
                (seed_fp,),
            ):
                tname = tr["target_type"]
                for imp_tr in self.conn.execute(
                    f"""
                    SELECT t.file_path
                    FROM type_relations t
                    JOIN files f ON f.path = t.file_path
                    WHERE t.target_type = ?
                      AND t.relation IN ('implements', 'extends')
                      AND f.file_role IN ({ph_roles})
                    LIMIT 6
                    """,
                    (tname, *roles),
                ):
                    impl_fp = imp_tr["file_path"]
                    if impl_fp != seed_fp:
                        consider(
                            impl_fp,
                            0.0028 * decay,
                            "type_graph",
                            degree=self._type_degree(impl_fp),
                        )

        if not best_bonus:
            return []
        nb_paths = list(best_bonus.keys())
        ph = ",".join("?" for _ in nb_paths)
        valid = {
            r["path"]
            for r in self.conn.execute(
                f"SELECT path FROM files WHERE path IN ({ph}) AND file_role IN ({ph_roles})",
                (*nb_paths, *roles),
            )
        }
        return [(fp, bonus, src) for fp, (bonus, src) in best_bonus.items() if fp in valid]

    def search_files(
        self,
        lexical_query: str,
        semantic_query: str | None = None,
        mode: str = "hybrid_graph",
        top_k: int = 20,
        include_tests: bool = False,
        include_docs: bool = False,
        roles: tuple[str, ...] | None = None,
        likely_paths: list[str] | None = None,
        cochange_override: dict[str, list[tuple[str, int]]] | None = None,
        prebuilt_fts: bool = False,
        search_scope: list[str] | None = None,
        scope_min_results: int = 3,
        exclude_commit: str | None = None,
    ) -> list[RetrievalHit]:
        """Search and rank files with separated symbol/summary KNNs and calibrated graph.

        ``search_scope`` is a hard restriction (path prefixes) distinct from the
        soft ``likely_paths`` bonus: when fewer than ``scope_min_results`` hits
        match the scope, the search falls back to the global index so a too-narrow
        scope never empties the results.

        ``exclude_commit`` removes one commit from the message-intent channel
        (leave-one-out for the benchmark: the case's own commit message would
        trivially self-match the query).
        """
        active_roles = self._allowed_roles(include_tests, include_docs, roles)
        sem_q = semantic_query or lexical_query
        ltr_model = self._ltr
        # H4 : le suffixe ``_ltr`` est retiré dans tous les cas ; le
        # re-classement ne s'active que si un modèle est injecté (sans
        # modèle, le mode se comporte comme son équivalent de base).
        if mode.endswith("_ltr"):
            mode = mode[: -len("_ltr")]
            use_ltr = ltr_model is not None
        else:
            use_ltr = False
        scores: dict[str, float] = {}
        sources: dict[str, set[str]] = {}
        best_sym: dict[str, dict] = {}
        rrf_k = 60.0

        def add_rank(
            fpath: str, rank: int, weight: float, src: str, meta: dict | None = None
        ) -> None:
            scores[fpath] = scores.get(fpath, 0.0) + weight / (rrf_k + rank)
            sources.setdefault(fpath, set()).add(src)
            if meta and fpath not in best_sym and meta.get("symbol_id"):
                best_sym[fpath] = meta

        if mode in ("fts", "hybrid_rrf", "hybrid_graph"):
            fts_hits = self._fts_symbol_search(
                lexical_query, limit=60, roles=active_roles, prebuilt_fts=prebuilt_fts
            )
            seen_f: set[str] = set()
            rank = 0
            for h in fts_hits:
                fp = h["file_path"]
                if fp not in seen_f:
                    seen_f.add(fp)
                    rank += 1
                    add_rank(fp, rank, 1.0, "fts", h)

            file_hits = self._fts_files_search(
                lexical_query, limit=30, roles=active_roles, prebuilt_fts=prebuilt_fts
            )
            for rank_f, h in enumerate(file_hits, start=1):
                add_rank(h["file_path"], rank_f, 0.6, "fts_file")

            ui_hits = self._fts_ui_search(
                lexical_query, limit=25, roles=active_roles, prebuilt_fts=prebuilt_fts
            )
            seen_u: set[str] = set()
            rank_u = 0
            for h in ui_hits:
                fp = h["file_path"]
                if fp not in seen_u:
                    seen_u.add(fp)
                    rank_u += 1
                    add_rank(fp, rank_u, 0.5, "ui_literal")

        if mode in ("vector", "hybrid_rrf", "hybrid_graph"):
            vec_sim: dict[str, float] = {}  # best raw cosine similarity per file

            def _note_sim(fp: str, distance: float) -> None:
                sim = min(1.0, max(0.0, 1.0 - float(distance)))  # cosine distance -> similarity
                if sim > vec_sim.get(fp, -1.0):
                    vec_sim[fp] = sim

            vec_hits = self._vector_symbol_search(sem_q, k=60, roles=active_roles)
            seen_v: set[str] = set()
            rank_v = 0
            for h in vec_hits:
                fp = h["file_path"]
                _note_sim(fp, h["distance"])
                if fp not in seen_v:
                    seen_v.add(fp)
                    rank_v += 1
                    add_rank(fp, rank_v, 1.0, "vector", h)

            sum_hits = self._vector_summary_search(sem_q, k=20, roles=active_roles)
            for rank_s, h in enumerate(sum_hits, start=1):
                _note_sim(h["file_path"], h["distance"])
                add_rank(h["file_path"], rank_s, 0.35, "vec_summary")
        else:
            vec_sim = {}

        # Message-intent channel: files touched by past commits whose message
        # matches the query. Dedicated in `intent` mode; a fourth RRF channel
        # in hybrid_graph (weight calibrated on the benchmark).
        if mode == "intent":
            intent_hits = self._commit_intent_search(
                sem_q, k=top_k * 3, roles=active_roles, exclude_commit=exclude_commit
            )
            for rank_i, h in enumerate(intent_hits, start=1):
                add_rank(h["file_path"], rank_i, 1.0, "commit_intent")
        elif mode == "hybrid_graph":
            intent_hits = self._commit_intent_search(
                sem_q, k=20, roles=active_roles, exclude_commit=exclude_commit
            )
            for rank_i, h in enumerate(intent_hits, start=1):
                add_rank(h["file_path"], rank_i, 1.0, "commit_intent")

        if mode == "hybrid_graph" and scores:
            seed_files = [
                fp for fp, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True)[:5]
            ]
            for nb, bonus, src in self._graph_neighbors(
                seed_files, active_roles, cochange_override=cochange_override
            ):
                scores[nb] = scores.get(nb, 0.0) + bonus
                sources.setdefault(nb, set()).add(src)

        if likely_paths:
            prefixes = [p.strip("/") for p in likely_paths if p.strip("/")]
            for fp in list(scores.keys()):
                if any(pref in fp for pref in prefixes):
                    scores[fp] *= 1.25

        if search_scope:
            sprefixes = [p.strip("/") for p in search_scope if p.strip("/")]
            if sprefixes:
                scoped = {
                    fp: sc
                    for fp, sc in scores.items()
                    if any(fp == pref or fp.startswith(pref + "/") for pref in sprefixes)
                }
                if len(scoped) >= scope_min_results:
                    scores = scoped
                # sinon : fallback global — le périmètre suggéré était trop étroit.

        if use_ltr and ltr_model is not None and len(scores) > 1:
            # H4 : re-classement du vivier (top ``ltr_pool`` de la fusion) par
            # le modèle LTR ; le score retourné devient le score LTR.
            pool_items = sorted(scores.items(), key=lambda x: x[1], reverse=True)[
                : self._ltr_pool
            ]
            ctx = self._ensure_ltr_ctx()
            qtokens = tokenize_query(sem_q)
            feats = extract_features(ctx, qtokens, pool_items, sources, vec_sim)
            pool_paths = [fp for fp, _ in pool_items]
            scored = sorted(
                zip(pool_paths, (predict(ltr_model, f) for f in feats), strict=True),
                key=lambda x: x[1],
                reverse=True,
            )
            ranked = scored[:top_k]
        else:
            ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:top_k]
        hits: list[RetrievalHit] = []
        for fp, sc in ranked:
            meta = best_sym.get(fp, {})
            hits.append(
                RetrievalHit(
                    file_path=fp,
                    score=sc,
                    sources=sorted(sources.get(fp, set())),
                    symbol_id=meta.get("symbol_id"),
                    symbol_name=meta.get("symbol_name") or meta.get("name") or "",
                    parent_name=meta.get("parent_name") or "",
                    signature=meta.get("signature") or "",
                    start_line=meta.get("start_line") or 1,
                    end_line=meta.get("end_line") or 1,
                    vector_similarity=vec_sim.get(fp),
                )
            )
        return hits

    def search_symbols(
        self,
        lexical_query: str,
        semantic_query: str | None = None,
        top_k: int = 12,
        include_tests: bool = False,
        include_docs: bool = False,
        roles: tuple[str, ...] | None = None,
        likely_paths: list[str] | None = None,
        max_per_file: int = 3,
        max_overloads: int = 2,
        cochange_override: dict[str, list[tuple[str, int]]] | None = None,
        prebuilt_fts: bool = False,
        search_scope: list[str] | None = None,
        scope_min_results: int = 3,
    ) -> list[RetrievalHit]:
        """Search and rank individual symbols with separated summary priors, graph, and trivial-symbol penalty.

        ``search_scope`` hard-restricts results to the given path prefixes, with a
        global fallback when fewer than ``scope_min_results`` symbols match (see
        ``search_files``).
        """
        active_roles = self._allowed_roles(include_tests, include_docs, roles)
        sem_q = semantic_query or lexical_query
        rrf_k = 60.0
        scores: dict[int, float] = {}
        sources: dict[int, set[str]] = {}
        meta_map: dict[int, dict] = {}
        file_prior: dict[str, float] = {}

        fts_hits = self._fts_symbol_search(
            lexical_query, limit=120, roles=active_roles, prebuilt_fts=prebuilt_fts
        )
        for rank, h in enumerate(fts_hits, start=1):
            sid = int(h["symbol_id"])
            scores[sid] = scores.get(sid, 0.0) + 1.0 / (rrf_k + rank)
            sources.setdefault(sid, set()).add("fts")
            meta_map[sid] = h

        vec_hits = self._vector_symbol_search(sem_q, k=60, roles=active_roles)
        for rank, h in enumerate(vec_hits, start=1):
            sid = int(h["symbol_id"])
            scores[sid] = scores.get(sid, 0.0) + 1.0 / (rrf_k + rank)
            sources.setdefault(sid, set()).add("vector")
            meta_map.setdefault(sid, h)

        for rank_s, h in enumerate(
            self._vector_summary_search(sem_q, k=20, roles=active_roles), start=1
        ):
            fp = h["file_path"]
            file_prior[fp] = min(0.004, file_prior.get(fp, 0.0) + 0.5 / (rrf_k + rank_s))

        for rank_f, h in enumerate(
            self._fts_files_search(
                lexical_query, limit=25, roles=active_roles, prebuilt_fts=prebuilt_fts
            ),
            start=1,
        ):
            fp = h["file_path"]
            file_prior[fp] = min(0.004, file_prior.get(fp, 0.0) + 0.6 / (rrf_k + rank_f))

        for rank_u, h in enumerate(
            self._fts_ui_search(
                lexical_query, limit=20, roles=active_roles, prebuilt_fts=prebuilt_fts
            ),
            start=1,
        ):
            fp = h["file_path"]
            file_prior[fp] = min(0.004, file_prior.get(fp, 0.0) + 0.5 / (rrf_k + rank_u))

        if scores:
            seed_files_ordered: list[str] = []
            for sid, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True):
                fp = meta_map[sid]["file_path"]
                if fp not in seed_files_ordered:
                    seed_files_ordered.append(fp)
                    if len(seed_files_ordered) >= 5:
                        break
            graph_nbs = self._graph_neighbors(
                seed_files_ordered, active_roles, cochange_override=cochange_override
            )
            for nb, bonus, _src in graph_nbs:
                file_prior[nb] = file_prior.get(nb, 0.0) + bonus

            top60_files = {
                meta_map[sid]["file_path"]
                for sid, _ in sorted(scores.items(), key=lambda x: x[1], reverse=True)[:60]
            }
            for nb, bonus, src in sorted(graph_nbs, key=lambda x: x[1], reverse=True)[:5]:
                if nb in top60_files:
                    continue
                row = self.conn.execute(
                    """
                    SELECT id AS symbol_id, file_path, parent_name, name, symbol_type, signature, start_line, end_line
                    FROM symbols
                    WHERE file_path = ? AND symbol_type != 'method_chunk'
                    ORDER BY
                        CASE WHEN symbol_type IN ('method', 'sql_object', 'xml_query', 'jsp_scriptlet', 'js_function', 'rs_function', 'go_function', 'cs_method', 'cs_constructor', 'ex_function', 'ex_macro', 'cpp_function', 'cpp_method', 'cpp_constructor', 'cpp_destructor') THEN 0 ELSE 1 END,
                        CASE WHEN name LIKE 'get%' OR name LIKE 'set%' OR name LIKE 'is%' THEN 1 ELSE 0 END,
                        LENGTH(body_preview) DESC
                    LIMIT 1
                    """,
                    (nb,),
                ).fetchone()
                if row:
                    sid = int(row["symbol_id"])
                    if sid not in scores:
                        scores[sid] = 1.0 / (rrf_k + 60.0) + bonus
                        sources.setdefault(sid, set()).add(src)
                        meta_map[sid] = dict(row)

        prefixes = [p.strip("/") for p in likely_paths if p.strip("/")] if likely_paths else []
        raw_lex_low = lexical_query.lower()

        for sid in list(scores.keys()):
            m = meta_map[sid]
            fp = m["file_path"]
            sym_name = m.get("symbol_name") or m.get("name") or ""
            sym_type = m.get("symbol_type") or ""
            span = (m.get("end_line") or 1) - (m.get("start_line") or 1)

            if fp in file_prior:
                scores[sid] += 0.5 * file_prior[fp]
            if prefixes and any(pref in fp for pref in prefixes):
                scores[sid] *= 1.25

            # Deprioritize trivial constructors & short getters/setters unless explicitly queried
            is_trivial = sym_type == "constructor" or (
                span <= 5 and sym_name.startswith(("get", "set", "is")) and len(sym_name) > 3
            )
            if is_trivial and sym_name.lower() not in raw_lex_low:
                scores[sid] *= 0.55

        if search_scope:
            sprefixes = [p.strip("/") for p in search_scope if p.strip("/")]
            if sprefixes:
                scoped_ids = {
                    sid
                    for sid in scores
                    if any(
                        meta_map[sid]["file_path"] == pref
                        or meta_map[sid]["file_path"].startswith(pref + "/")
                        for pref in sprefixes
                    )
                }
                if len(scoped_ids) >= scope_min_results:
                    scores = {sid: sc for sid, sc in scores.items() if sid in scoped_ids}
                # sinon : fallback global — le périmètre suggéré était trop étroit.

        ranked_all = sorted(scores.items(), key=lambda x: x[1], reverse=True)
        hits: list[RetrievalHit] = []
        file_counts: dict[str, int] = {}
        overload_counts: dict[tuple[str, str], int] = {}
        top1_file = meta_map[ranked_all[0][0]]["file_path"] if ranked_all else ""

        for sid, sc in ranked_all:
            m = meta_map[sid]
            fp = m["file_path"]
            sym_name = m.get("symbol_name") or m.get("name") or ""
            file_limit = max(max_per_file, 5) if fp == top1_file else max_per_file
            if file_counts.get(fp, 0) >= file_limit:
                continue
            if overload_counts.get((fp, sym_name), 0) >= max_overloads:
                continue
            file_counts[fp] = file_counts.get(fp, 0) + 1
            overload_counts[(fp, sym_name)] = overload_counts.get((fp, sym_name), 0) + 1
            hits.append(
                RetrievalHit(
                    file_path=fp,
                    score=sc,
                    sources=sorted(sources[sid]),
                    symbol_id=sid,
                    symbol_name=sym_name,
                    parent_name=m.get("parent_name") or "",
                    signature=m.get("signature") or "",
                    start_line=m.get("start_line") or 1,
                    end_line=m.get("end_line") or 1,
                    symbol_type=m.get("symbol_type") or "",
                )
            )
            if len(hits) >= top_k:
                break
        return hits

    # --- Helpers for Pass 2 bounded tools ---

    def find_implementations(self, type_name: str, limit: int = 12) -> list[dict]:
        """Return classes/interfaces that extend or implement type_name."""
        short = type_name.split(".")[-1].strip()
        rows = self.conn.execute(
            """
            SELECT DISTINCT t.file_path, t.source_class, t.relation, t.target_type
            FROM type_relations t
            WHERE t.target_type = ? AND t.relation IN ('implements', 'extends')
            LIMIT ?
            """,
            (short, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def find_references(self, symbol_name: str, limit: int = 15) -> list[dict]:
        """Exact identifier search in code/config symbols via FTS5."""
        clean = symbol_name.strip().strip('"').strip("'")
        if not clean:
            return []
        class_hint = ""
        method_tok = clean
        if "." in clean:
            parts = [p for p in clean.split(".") if p]
            if len(parts) >= 2:
                class_hint = parts[-2].lower()
                method_tok = parts[-1]
        # Exact token match without splitting into unrelated OR words
        fts_q = f'"{method_tok.lower()}"'
        try:
            fetch_lim = limit * 3 if class_hint else limit
            rows = self.conn.execute(
                """
                SELECT s.file_path, s.parent_name, s.name, s.start_line, s.end_line
                FROM fts_symbols
                JOIN symbols s ON s.id = fts_symbols.symbol_id
                JOIN files f ON f.path = s.file_path
                WHERE fts_symbols MATCH ? AND f.file_role IN ('code', 'config')
                ORDER BY bm25(fts_symbols, 0.0, 2.0, 6.0, 10.0, 4.0, 3.0, 1.0, 5.0) ASC
                LIMIT ?
                """,
                (fts_q, fetch_lim),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        items = [dict(r) for r in rows]
        if class_hint:
            items.sort(
                key=lambda r: (
                    0
                    if (r.get("parent_name") or "").lower() == class_hint
                    or class_hint in (r.get("file_path") or "").lower()
                    else 1
                )
            )
        return items[:limit]

    def get_symbol_location(self, file_path: str, symbol_name: str) -> list[dict]:
        """Find line ranges for a symbol name inside file_path."""
        rows = self.conn.execute(
            """
            SELECT file_path, parent_name, name, symbol_type, start_line, end_line
            FROM symbols
            WHERE file_path LIKE ? AND (name = ? OR name LIKE ?)
            ORDER BY CASE WHEN symbol_type = 'method' THEN 0 ELSE 1 END, start_line
            LIMIT 5
            """,
            (f"%{file_path}", symbol_name, f"%{symbol_name}%"),
        ).fetchall()
        return [dict(r) for r in rows]
