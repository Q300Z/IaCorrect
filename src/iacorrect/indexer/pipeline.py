"""Orchestration de l'indexation : ``index_repository``, pipeline complet, jeu de modifications, lots de candidats et statistiques."""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from iacorrect import extractors as _extractors
from iacorrect.config import Settings, effective_embedding_model
from iacorrect.db import connect, init_schema, reset_index_db, split_identifier_tokens
from iacorrect.embeddings import pack_vector
from iacorrect.extractors import FileExtraction, expected_version_for, extract_file
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol, LLMClientProtocol
from iacorrect.vcs import VcsBackend, detect_vcs

from .errors import EmbeddingModelMismatchError
from .llm_phases import (
    _LEGACY_EMBED_CONTEXT_VERSION,
    EMBED_CONTEXT_VERSION,
    _build_symbol_embed_text,
    _generate_class_summaries,
    _sync_commit_messages,
)
from .rebuild import (
    _cleanup_stale_rebuilds,
    _discard_rebuild,
    _preflight_full_rebuild,
    _rebuild_tmp_path,
    _swap_rebuilt_db,
)
from .scan import _ensure_iacorrect_gitignored, _is_supported_file, _walk_repo


def _ix():
    """Accès à la façade du paquet (ancre de namespace pour les patches tests)."""
    from iacorrect import indexer as _pkg

    return _pkg


logger = logging.getLogger(__name__)

def _delete_file_data(
    conn: sqlite3.Connection,
    file_path: str,
    purge_cochanges: bool = False,
    purge_commit_refs: bool = True,
) -> None:
    sym_ids = [
        r["id"] for r in conn.execute("SELECT id FROM symbols WHERE file_path = ?", (file_path,))
    ]
    if sym_ids:
        placeholders = ",".join("?" for _ in sym_ids)
        conn.execute(f"DELETE FROM fts_symbols WHERE symbol_id IN ({placeholders})", sym_ids)
    conn.execute("DELETE FROM symbols WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM file_imports WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM type_relations WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM ui_strings WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM doc_meta WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM fts_ui WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM fts_files WHERE file_path = ?", (file_path,))

    for tbl, itype in (("vec_symbols", "symbol"), ("vec_summaries", "file_summary")):
        vec_ids = [
            r["item_id"]
            for r in conn.execute(
                "SELECT item_id FROM vec_item_map WHERE file_path = ? AND item_type = ?",
                (file_path, itype),
            )
        ]
        if vec_ids:
            ph = ",".join("?" for _ in vec_ids)
            conn.execute(f"DELETE FROM {tbl} WHERE item_id IN ({ph})", vec_ids)
            conn.execute(f"DELETE FROM vec_item_map WHERE item_id IN ({ph})", vec_ids)

    if purge_cochanges:
        conn.execute(
            "DELETE FROM co_changes WHERE file_a = ? OR file_b = ?",
            (file_path, file_path),
        )

    # Commit history rows are kept (immutable), but file references to the
    # deleted path must go so the intent channel never surfaces dead files.
    # ``purge_commit_refs=False`` (ré-extraction d'un fichier toujours présent
    # : le remplace-ahead du lot d'écriture) préserve les refs — sinon chaque
    # ré-extraction détruit silencieusement le mapping commit→fichiers du
    # canal intent, qui n'est jamais reconstruit (sync additif par hash).
    if purge_commit_refs:
        conn.execute("DELETE FROM commit_files WHERE file_path = ?", (file_path,))


def _apply_co_changes(
    conn: sqlite3.Connection,
    commits_files: list[list[str]],
    max_files: int,
) -> int:
    tracked_files = {r["path"] for r in conn.execute("SELECT path FROM files")}
    pairs_updated = 0
    for files in commits_files:
        unique_files = sorted({f for f in files if f in tracked_files})
        if len(unique_files) < 2 or len(unique_files) > max_files:
            continue
        for a, b in itertools.combinations(unique_files, 2):
            conn.execute(
                """
                INSERT INTO co_changes(file_a, file_b, weight)
                VALUES (?, ?, 1)
                ON CONFLICT(file_a, file_b) DO UPDATE SET weight = weight + 1
                """,
                (a, b),
            )
            pairs_updated += 1
    return pairs_updated


#: Mechanical commit messages carry no change intent (release automation).


def index_repository(
    settings: Settings,
    full: bool = False,
    force_reembed: bool = False,
    summarize: bool = False,
    max_summaries: int = 60,
    generate_commit_messages: bool = False,
    max_generated_commit_messages: int = 100,
    embedder: EmbedderProtocol | None = None,
    llm: LLMClientProtocol | None = None,
    memory_guard: MemoryGuard | None = None,
) -> dict:
    """Index or incrementally update the repository in SQLite.

    Thin orchestrator: each phase lives in its own testable function —
    _open_index_db (consistency guards / rebuild), _compute_change_set (VCS
    diff), _purge_deleted_and_stale, _index_candidate_batches (extract /
    embed / write) and _finalize_index (co-change + metadata).

    P0-3: a full rebuild runs against a temporary database that is swapped in
    atomically (``os.replace``) once every phase succeeded. The existing index
    therefore survives any crash, interruption or error mid-rebuild.

    P1.5: a no-op run (tree byte-identical to the last indexed run) is answered
    by :func:`_fast_path_up_to_date` before the embedder is built — no model
    load, no write open, no stale-rows scan.
    """
    # P1.5 : fast-path — l'arbre est-il byte-identique au dernier run indexé ?
    if not (full or force_reembed or summarize or generate_commit_messages):
        fast_result = _fast_path_up_to_date(settings)
        if fast_result is not None:
            return fast_result

    vcs = detect_vcs(settings.repo_dir, expected=settings.expected_vcs)
    head_rev = vcs.head_revision()
    if memory_guard is not None:
        memory_guard.check_now("index start")

    active_embedder: EmbedderProtocol = embedder if embedder is not None else _ix().make_embedder(
        settings.embedding_model, settings.cache_dir, settings.embedding_url,
        api_key=settings.embedding_api_key,
    )
    emb_dim = active_embedder.dim

    pipeline_args: dict[str, Any] = dict(
        vcs=vcs,
        head_rev=head_rev,
        emb_dim=emb_dim,
        full=full,
        force_reembed=force_reembed,
        active_embedder=active_embedder,
        summarize=summarize,
        max_summaries=max_summaries,
        generate_commit_messages=generate_commit_messages,
        max_generated_commit_messages=max_generated_commit_messages,
        llm=llm,
        memory_guard=memory_guard,
    )

    # P0-3 : préflight en lecture seule — un rebuild complet part sur une base
    # temporaire échangée atomiquement ; l'incrémental écrit en place.
    if _preflight_full_rebuild(settings, vcs, head_rev, emb_dim, full, force_reembed):
        return _index_with_atomic_swap(settings, pipeline_args)

    return _run_index_pipeline(settings, **pipeline_args)


def _index_with_atomic_swap(settings: Settings, pipeline_args: dict) -> dict:
    """Run a full rebuild on a temporary DB, then swap it in atomically (P0-3).

    Any failure (extraction, embedding, interruption) leaves the original
    index untouched: the temporary database is discarded and the exception is
    propagated. On success the swap replaces the old file in one step.
    """
    _cleanup_stale_rebuilds(settings.db_path)
    tmp_path = _rebuild_tmp_path(settings.db_path)
    tmp_settings = replace(settings, db_path=tmp_path)
    try:
        result = _run_index_pipeline(tmp_settings, **pipeline_args)
    except BaseException:
        _discard_rebuild(tmp_path)
        raise
    _swap_rebuilt_db(tmp_path, settings.db_path)
    return result


def _run_index_pipeline(
    settings: Settings,
    *,
    vcs: VcsBackend,
    head_rev: str,
    emb_dim: int,
    full: bool,
    force_reembed: bool,
    active_embedder: EmbedderProtocol,
    summarize: bool,
    max_summaries: int,
    generate_commit_messages: bool,
    max_generated_commit_messages: int,
    llm: LLMClientProtocol | None,
    memory_guard: MemoryGuard | None,
) -> dict:
    """Run every indexing phase against ``settings.db_path`` and return stats."""
    conn, last_rev, prev_dirty, full = _open_index_db(
        settings, vcs, head_rev, full, emb_dim, force_reembed
    )

    # Lot H1 : détection du re-embed global. L'index porte une clé méta
    # ``embed_context_version`` ; absente sur les index hérités (texte embedé
    # sans contexte structurel = version "1" implicite). Tant que la version
    # stockée est antérieure, TOUS les vecteurs de symboles sont re-embedés
    # (one-shot) au prochain run incrémental — un index neuf (``full``) ou
    # sans historique n'a rien à re-embeder.
    stored_ctx_row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (EMBED_CONTEXT_META_KEY,)
    ).fetchone()
    stored_ctx_version = (
        stored_ctx_row["value"] if stored_ctx_row else _LEGACY_EMBED_CONTEXT_VERSION
    )
    reembed_all = (
        not full
        and last_rev is not None
        and stored_ctx_version != str(EMBED_CONTEXT_VERSION)
    )

    unindexed_extensions: dict[str, int] = {}
    candidate_paths, deleted_paths, current_dirty, fingerprint = _compute_change_set(
        conn, settings, vcs, last_rev, head_rev, prev_dirty, unindexed=unindexed_extensions
    )

    actually_deleted = _purge_deleted_and_stale(conn, settings, deleted_paths)

    if reembed_all:
        # Le court-circuit du fingerprint (E2) peut avoir vidé les candidats :
        # toutes les lignes encore en base sont des candidats au re-embed,
        # indépendamment du jeu de modifications.
        candidate_paths.update(r["path"] for r in conn.execute("SELECT path FROM files"))
        # H1 durci : purge atomique de TOUS les vecteurs de symboles AVANT le
        # re-embed (les vecteurs de résumés ``file_summary`` sont préservés).
        # Un crash en cours de migration ne peut plus laisser un mélange
        # v1/v2 : la table ne contient alors que les vecteurs v2 déjà écrits
        # (ou rien) — la recherche dégrade vers le lexical/graphe au lieu de
        # rendre des hits sémantiquement incohérents. Le run suivant rejoue
        # le re-embed complet (clé méta toujours absente : at-least-once).
        with conn:
            conn.execute(
                """
                DELETE FROM vec_symbols
                WHERE item_id IN (
                    SELECT item_id FROM vec_item_map WHERE item_type = 'symbol'
                )
                """
            )
            conn.execute("DELETE FROM vec_item_map WHERE item_type = 'symbol'")
        logger.info(
            "Embed context v%s -> v%s : re-embed global des vecteurs de symboles (one-shot).",
            stored_ctx_version,
            EMBED_CONTEXT_VERSION,
        )

    batch = _ix()._index_candidate_batches(
        conn,
        settings,
        active_embedder,
        sorted(candidate_paths),
        full,
        memory_guard,
        reembed_all=reembed_all,
    )

    co_pairs = _finalize_index(
        conn,
        settings,
        vcs,
        head_rev,
        last_rev,
        prev_dirty,
        current_dirty,
        emb_dim,
        had_changes=bool(deleted_paths) or batch.upserted_files > 0,
        reindex_fingerprint=fingerprint,
        unindexed_extensions=unindexed_extensions,
    )

    commits_stored, commit_vectors, commit_messages_generated = _sync_commit_messages(
        conn,
        vcs,
        active_embedder,
        last_rev,
        head_rev,
        full,
        generate_missing=generate_commit_messages,
        max_generated=max_generated_commit_messages,
        llm=llm,
        settings=settings,
        memory_guard=memory_guard,
    )

    summaries_generated = 0
    summaries_remaining = 0
    if summarize:
        summaries_generated, summaries_remaining = _generate_class_summaries(
            conn,
            settings,
            active_embedder,
            max_summaries=max_summaries,
            llm=llm,
            memory_guard=memory_guard,
        )

    stats = get_stats(conn)
    conn.close()
    return {
        "head_commit": head_rev,
        "upserted_files": batch.upserted_files,
        "deleted_files": actually_deleted,
        "embedded_symbols": batch.embedded_symbols,
        "reused_symbols": batch.reused_symbols,
        # Lot H1 : True quand ce run re-embed tous les vecteurs de symboles
        # parce que l'index portait une version de contexte embedé antérieure.
        "embed_context_reembedded": reembed_all,
        "cochange_pairs_updated": co_pairs,
        "commits_stored": commits_stored,
        "commit_vectors_embedded": commit_vectors,
        "commit_messages_generated": commit_messages_generated,
        "summaries_generated": summaries_generated,
        "summaries_eligible_remaining": summaries_remaining,
        "stats": stats,
    }


def _open_index_db(
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    full: bool,
    emb_dim: int,
    force_reembed: bool = False,
) -> tuple[sqlite3.Connection, str | None, set[str], bool]:
    """Open the index DB, applying every consistency guard that forces a rebuild.

    Guards: unreadable meta -> rebuild; embedding model/dim change -> fail-fast
    unless ``force_reembed`` (explicit ``--force-reembed``) authorises the
    rebuild; repository identity change (``svn switch``, repo swap) -> rebuild;
    non-linear history or rollback -> rebuild.
    Returns (conn, last_rev, prev_dirty, full).
    """
    meta: dict[str, str] = {}
    # Guard against missing/corrupt meta or embedding model/dim mismatch
    if not full and settings.db_path.exists():
        try:
            tmp_conn = connect(settings.db_path)
            meta = {r["key"]: r["value"] for r in tmp_conn.execute("SELECT key, value FROM meta")}
            tmp_conn.close()
        except sqlite3.Error:
            meta = {}
            full = True
        prev_model = meta.get("embedding_model")
        prev_dim = meta.get("embedding_dim")
        current_model = effective_embedding_model(settings)
        if (prev_model and prev_model != current_model) or (
            prev_dim and int(prev_dim) != emb_dim
        ):
            if not force_reembed:
                # P0-2 : ne jamais détruire l'index silencieusement. Le rebuild
                # n'a lieu que sur opt-in explicite (--force-reembed).
                raise EmbeddingModelMismatchError(
                    prev_model or "?",
                    prev_dim or "?",
                    current_model,
                    emb_dim,
                )
            logger.warning(
                "Embedding model changed (%s/%s -> %s/%s); --force-reembed given, full rebuild.",
                prev_model,
                prev_dim,
                current_model,
                emb_dim,
            )
            full = True

        # Checkout identity guard: `svn switch` (or a repo swap) changes the
        # identity without necessarily changing the revision number.
        identity = vcs.repository_identity()
        prev_identity = meta.get("repo_identity")
        if prev_identity and prev_identity != identity:
            logger.info(
                "Repository identity changed (%s -> %s); forcing full rebuild.",
                prev_identity,
                identity,
            )
            full = True

    if full:
        # In-place reset (DROP tables) rather than file deletion: on Windows a
        # concurrent reader would otherwise trip WinError 32 on the unlink.
        reset_index_db(settings.db_path)

    _ensure_iacorrect_gitignored(settings.repo_dir, settings.db_path)
    conn = connect(settings.db_path)
    init_schema(conn, emb_dim)

    row = conn.execute("SELECT value FROM meta WHERE key = 'last_indexed_commit'").fetchone()
    last_rev = None if full else (row["value"] if row else None)

    dirty_row = conn.execute("SELECT value FROM meta WHERE key = 'last_dirty_paths'").fetchone()
    prev_dirty: set[str] = (
        set(json.loads(dirty_row["value"])) if dirty_row and dirty_row["value"] else set()
    )

    needs_rebuild = (
        last_rev is not None and last_rev != head_rev and vcs.needs_full_rebuild(last_rev, head_rev)
    )

    if needs_rebuild:
        logger.info(
            "Non-linear history or rollback (%s -> %s); rebuilding index.", last_rev, head_rev
        )
        conn.close()
        reset_index_db(settings.db_path)
        conn = connect(settings.db_path)
        init_schema(conn, emb_dim)
        last_rev = None
        prev_dirty.clear()

    return conn, last_rev, prev_dirty, full


#: meta key persisting the E2 re-index fingerprint: proves the index is current
#: for (head_rev, dirty working-tree set, extractor versions) so a later
#: ``iacorrect index`` can skip the stale_rows scan and dirty re-verification.
FINGERPRINT_META_KEY = "reindex_fingerprint"

#: Lot H1 — meta key portant la version du contexte structurel embedé avec
#: laquelle l'index a été construit. Absente sur les index hérités (version
#: "1" implicite, texte sans préfixe de chemin/hiérarchie) ; toute valeur
#: antérieure à ``EMBED_CONTEXT_VERSION`` déclenche un re-embed one-shot de
#: tous les vecteurs de symboles au run incrémental suivant. Écrit par
#: ``_finalize_index`` de façon inconditionnelle (même patron que le
#: fingerprint). Ne pas confondre avec les versions d'extraction
#: (``expected_version_for``) : la sortie d'extraction, elle, est inchangée.
EMBED_CONTEXT_META_KEY = "embed_context_version"


def _version_fingerprint() -> str:
    """Stable identity of extractor output versions.

    Read through the module at call time so tests can patch
    ``iacorrect.extractors.EXTRACTOR_VERSION`` / ``LANGUAGE_VERSIONS`` and the
    fingerprint follows. Covers both the global baseline (EXTRACTOR_VERSION,
    which re-extracts every language) and per-language bumps above it.
    """
    declared = ",".join(
        f"{lang}={ver}" for lang, ver in sorted(_extractors.LANGUAGE_VERSIONS.items())
    )
    return f"{_extractors.EXTRACTOR_VERSION}|{declared}"


def _dirty_set_fingerprint(settings: Settings, rel_paths: set[str]) -> str:
    """SHA-256 of (path, content hash) for each dirty path, sorted.

    Content-based — NOT mtime + size: an edit that preserves both (a
    same-size rewrite, or ``touch -r`` restoring the timestamp) must still
    bust the E2 short-circuit. This matches the currency of the staleness
    annotations elsewhere in the tool (``sha256_text(read_text_robust(path))``,
    the exact computation used for per-file ``content_hash``). The dirty set
    is the set of uncommitted changes — small, and read by the extractor
    anyway on the runs where the fingerprint does not match.
    """
    digest = hashlib.sha256()
    for rel in sorted(rel_paths):
        full = settings.repo_dir / rel
        try:
            content_hash = (
                _extractors.sha256_text(_extractors.read_text_robust(full))
                if full.is_file()
                else None
            )
        except OSError:
            # Unreadable or disappeared between enumeration and
            # fingerprinting: sentinel so the hash can never equal a run
            # where the file was present and readable.
            content_hash = None
        digest.update(f"{rel}\t{content_hash or '-'}\n".encode())
    return digest.hexdigest()


def _path_set_fingerprint(rel_paths: set[str]) -> str:
    """SHA-256 over sorted relative paths — deletion set (no content: the
    files are already gone from the working tree)."""
    digest = hashlib.sha256()
    for rel in sorted(rel_paths):
        digest.update(f"{rel}\n".encode())
    return digest.hexdigest()


def _fingerprint_value(
    head_rev: str, dirty_hash: str, del_hash: str, version_hash: str
) -> str:
    """Serialize the fingerprint stored in meta (JSON, stable key order).

    P1.5 : ``del`` (uncommitted deletion set) joins the fingerprint so that a
    fingerprint match strictly means « rien à faire » — the fast path
    (:func:`_fast_path_up_to_date`) relies on this property. Fingerprints
    persisted before this change lack the ``del`` key and simply never match
    (one normal run re-persists the new shape).
    """
    return json.dumps(
        {
            "head": head_rev,
            "dirty": dirty_hash,
            "del": del_hash,
            "ver": version_hash,
        },
        sort_keys=True,
    )


def _read_stored_fingerprint(conn: sqlite3.Connection) -> dict | None:
    """Return the persisted fingerprint dict, or None (absent/corrupt/old shape)."""
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (FINGERPRINT_META_KEY,)
    ).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["value"])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not {"head", "dirty", "ver"} <= set(data):
        return None
    return data


#: meta key persistant le fingerprint de la config de support (P1.5) :
#: règles d'exclusion, taille max, repli texte brut — les réglages qui
#: décident QUELS fichiers sont indexés. Permet au fast-path de détecter un
#: changement de config qui, sinon, ne serait visible que via le scan
#: stale-rows d'un run normal.
SUPPORT_FINGERPRINT_META_KEY = "support_fingerprint"


def _support_fingerprint(settings: Settings) -> str:
    """Hash stable des réglages influant sur le support des fichiers."""
    payload = json.dumps(
        {
            "excluded_dirs": sorted(settings.excluded_dirs),
            "exclude_patterns": sorted(settings.exclude_patterns),
            "excluded_extensions": sorted(settings.excluded_extensions),
            "allow_generic_text": settings.allow_generic_text,
            "max_file_bytes": settings.max_file_bytes,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _fast_path_up_to_date(settings: Settings) -> dict | None:
    """P1.5 — réponse « rien à faire » sans aucun coûteux travail.

    Renvoie le dict de résultat (``up_to_date: True``) quand TOUTES les
    conditions d'un run no-op tiennent, vérifiées en lecture seule AVANT
    toute construction d'embedder ou ouverture en écriture :

    - fingerprint E2 complet identique (head, set dirty par contenu,
      suppressions non commitées, versions d'extracteurs) — voir
      :func:`_compute_change_set` ;
    - config de support inchangée (:data:`SUPPORT_FINGERPRINT_META_KEY`) —
      sinon seul le scan stale-rows d'un run normal peut purger les lignes ;
    - modèle d'embedding inchangé — sinon le run normal lève
      ``EmbeddingModelMismatchError`` (fail-fast préservé) ;
    - aucun re-embed de symboles en attente (version de contexte lot H1) ;
    - identité du dépôt inchangée (``svn switch``, repo échangé).

    Refuse (None) quand un rebuild complet, ``--force-reembed``, la
    génération de résumés ou de messages de commit est demandée — ceux-ci
    ont du travail même sur un arbre inchangé. Les dépôts sans VCS ne
    matchent jamais (le fingerprint n'est persisté que sur le chemin
    incrémental VCS). Toute erreur inattendue dégrade vers ``None`` : le
    fast-path ne doit jamais casser l'indexation.
    """
    if not settings.db_path.exists():
        return None
    try:
        conn = connect(settings.db_path, read_only=True, immutable=settings.immutable_reads)
    except sqlite3.Error:
        return None
    try:
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
        stored_fp = _read_stored_fingerprint(conn)
        if stored_fp is None:
            return None
        if meta.get("embedding_model") != effective_embedding_model(settings):
            return None
        stored_ctx = meta.get(EMBED_CONTEXT_META_KEY) or _LEGACY_EMBED_CONTEXT_VERSION
        if stored_ctx != str(EMBED_CONTEXT_VERSION):
            return None
        if meta.get(SUPPORT_FINGERPRINT_META_KEY) != _support_fingerprint(settings):
            return None
        vcs = detect_vcs(settings.repo_dir, expected=settings.expected_vcs)
        head_rev = vcs.head_revision()
        if stored_fp.get("head") != head_rev:
            return None
        prev_identity = meta.get("repo_identity")
        if prev_identity is not None and prev_identity != vcs.repository_identity():
            return None
        # Miroir strict du calcul de :func:`_compute_change_set` (branche VCS,
        # last_rev == head_rev) : set dirty = upserts non commitées supportés,
        # set deletions = suppressions + upserts devenus non supportés.
        wt = vcs.uncommitted_changes()
        deleted = set(wt.deleted_paths)
        dirty: set[str] = set()
        for p in wt.upsert_paths:
            if _is_supported_file(p, settings):
                dirty.add(p)
            else:
                deleted.add(p)
        if (
            stored_fp.get("dirty") != _dirty_set_fingerprint(settings, dirty)
            or stored_fp.get("del") != _path_set_fingerprint(deleted)
            or stored_fp.get("ver") != _version_fingerprint()
        ):
            return None
        logger.info(
            "Fast path: index up to date at %s (embedder not built, no write).",
            head_rev[:10],
        )
        return {
            "head_commit": head_rev,
            "upserted_files": 0,
            "deleted_files": 0,
            "embedded_symbols": 0,
            "reused_symbols": 0,
            "embed_context_reembedded": False,
            "cochange_pairs_updated": 0,
            "commits_stored": 0,
            "commit_vectors_embedded": 0,
            "commit_messages_generated": 0,
            "summaries_generated": 0,
            "summaries_eligible_remaining": 0,
            "stats": get_stats(conn),
            "up_to_date": True,
        }
    except (sqlite3.Error, OSError, ValueError):
        return None
    finally:
        conn.close()


def _compute_change_set(
    conn: sqlite3.Connection,
    settings: Settings,
    vcs: VcsBackend,
    last_rev: str | None,
    head_rev: str,
    prev_dirty: set[str],
    unindexed: dict[str, int] | None = None,
) -> tuple[set[str], set[str], set[str], str | None]:
    """Compute upsert candidates, deletions, dirty paths and the E2 fingerprint.

    Three modes: full scan (no previous revision), filesystem incremental
    (no VCS), and VCS-driven incremental (diff since last revision + uncommitted
    changes + re-verification of previously dirty paths).

    Returns ``(candidate_paths, deleted_paths, current_dirty, fingerprint)``.
    The fingerprint (JSON string) is only produced on the VCS incremental path
    (None elsewhere) and must be persisted by :func:`_finalize_index` at the
    end of the run — never before, so a crash mid-run can never leave a false
    "up to date" claim behind.
    """

    deleted_paths: set[str] = set()
    candidate_paths: set[str] = set()
    current_dirty: set[str] = set()

    if last_rev is None:
        candidate_paths.update(_walk_repo(settings, unindexed=unindexed))
        logger.info("Full scan: %d supported files found.", len(candidate_paths))
        return candidate_paths, deleted_paths, current_dirty, None
    if head_rev == "no-vcs" and last_rev == "no-vcs":
        disk_paths = set(_walk_repo(settings, unindexed=unindexed))
        db_paths = {r["path"] for r in conn.execute("SELECT path FROM files")}
        deleted_paths = db_paths - disk_paths
        candidate_paths = disk_paths
        logger.info(
            "Filesystem incremental scan: %d files on disk, %d deleted.",
            len(candidate_paths),
            len(deleted_paths),
        )
        return candidate_paths, deleted_paths, current_dirty, None
    else:
        stored_fp = _read_stored_fingerprint(conn)

        if last_rev != head_rev:
            diff = vcs.diff_since(last_rev, head_rev)
            deleted_paths.update(diff.deleted_paths)
            for ddir in diff.deleted_dirs:
                for fr in conn.execute("SELECT path FROM files WHERE path LIKE ?", (f"{ddir}/%",)):
                    deleted_paths.add(fr["path"])
            for p in diff.upsert_paths:
                if _is_supported_file(p, settings):
                    candidate_paths.add(p)
                else:
                    deleted_paths.add(p)

        wt = vcs.uncommitted_changes()
        deleted_paths.update(wt.deleted_paths)
        for p in wt.upsert_paths:
            if _is_supported_file(p, settings):
                candidate_paths.add(p)
                current_dirty.add(p)
            else:
                deleted_paths.add(p)

        # E2 : fingerprint of the run state — (head_rev, dirty set by
        # path+content hash, extractor versions). When it matches the value
        # persisted at the end of the previous run, the working tree is
        # byte-identical to what was indexed last: skip the prev_dirty
        # re-verification and the stale_rows scan, and drop the dirty
        # candidates (already indexed, content hash would skip them anyway).
        fp_dirty = _dirty_set_fingerprint(settings, current_dirty)
        fp_del = _path_set_fingerprint(deleted_paths)
        fp_ver = _version_fingerprint()
        fingerprint = _fingerprint_value(head_rev, fp_dirty, fp_del, fp_ver)
        if (
            last_rev == head_rev
            and stored_fp is not None
            and stored_fp.get("head") == head_rev
            and stored_fp.get("dirty") == fp_dirty
            and stored_fp.get("del") == fp_del
            and stored_fp.get("ver") == fp_ver
        ):
            candidate_paths.clear()
            logger.info(
                "Index up to date (fingerprint match at %s; %d dirty file(s) left untouched).",
                head_rev[:10],
                len(current_dirty),
            )
            return candidate_paths, deleted_paths, current_dirty, fingerprint

        # Re-verify previously dirty paths in case they were reverted or deleted
        for old_dp in prev_dirty:
            full_p = settings.repo_dir / old_dp
            if not full_p.is_file() or not _is_supported_file(old_dp, settings):
                deleted_paths.add(old_dp)
            else:
                candidate_paths.add(old_dp)

        # Extractor version bump: re-extract IN PLACE every file whose stored
        # output version differs from the version expected for its language
        # (per-language OUTPUT_VERSIONS, floored at EXTRACTOR_VERSION). The
        # per-file check in the batch loop then refuses to skip them, while
        # unchanged summaries and symbol vectors survive — no wasteful LLM
        # re-summarization or re-embedding, and no table drop (co-change history
        # and meta are preserved). Bumping one language's version therefore only
        # re-extracts that language's files.
        stale_rows = [
            row
            for row in conn.execute("SELECT path, language, extractor_version FROM files")
            if row["extractor_version"] is None
            or row["extractor_version"] != expected_version_for(row["language"])
        ]
        if stale_rows:
            candidate_paths.update(row["path"] for row in stale_rows)
            logger.info(
                "Extractor version changed: %d file(s) will be re-extracted in place.",
                len(stale_rows),
            )

        deleted_paths -= candidate_paths
        if not candidate_paths and not deleted_paths and last_rev == head_rev:
            logger.info("Index already up to date at %s.", head_rev[:10])
        else:
            logger.info(
                "Incremental update (%s -> %s): %d upsert candidates, %d deleted",
                last_rev[:10],
                head_rev[:10],
                len(candidate_paths),
                len(deleted_paths),
            )

    return candidate_paths, deleted_paths, current_dirty, fingerprint


def _purge_deleted_and_stale(
    conn: sqlite3.Connection, settings: Settings, deleted_paths: set[str]
) -> int:
    """Delete indexed data for removed files, then prune stale DB rows.

    Stale rows are files that are no longer supported (e.g. exclusion config
    changes such as bin/) or no longer exist on disk. Git-ignored paths never
    surface as deletion candidates, so stale rows would otherwise linger forever
    and pollute search results.
    """
    actually_deleted = 0
    if deleted_paths:
        with conn:
            for dpath in sorted(deleted_paths):
                exists_row = conn.execute("SELECT 1 FROM files WHERE path = ?", (dpath,)).fetchone()
                if exists_row is not None:
                    _delete_file_data(conn, dpath, purge_cochanges=True)
                    conn.execute("DELETE FROM files WHERE path = ?", (dpath,))
                    actually_deleted += 1

    stale_paths = []
    for row in conn.execute("SELECT path FROM files"):
        spath = row["path"]
        # Support check first (pure CPU, no I/O): unsupported rows (e.g. bin/
        # after an exclusion change) skip the filesystem stat entirely.
        if (
            not _is_supported_file(spath, settings, check_gitignore=False)
            or not (settings.repo_dir / spath).is_file()
        ):
            stale_paths.append(spath)
    if stale_paths:
        with conn:
            for spath in stale_paths:
                _delete_file_data(conn, spath, purge_cochanges=True)
                conn.execute("DELETE FROM files WHERE path = ?", (spath,))
        actually_deleted += len(stale_paths)
        logger.info("Pruned %d stale DB entries (unsupported or deleted).", len(stale_paths))

    return actually_deleted


@dataclass
class _BatchStats:
    """Aggregated counters of the extract/embed/write phase."""

    upserted_files: int = 0
    embedded_symbols: int = 0
    reused_symbols: int = 0


def _index_candidate_batches(
    conn: sqlite3.Connection,
    settings: Settings,
    active_embedder: EmbedderProtocol,
    sorted_candidates: list[str],
    full: bool,
    memory_guard: MemoryGuard | None,
    reembed_all: bool = False,
) -> _BatchStats:
    """Stream extraction, embedding, and SQLite writes in bounded file batches.

    ``reembed_all`` (Lot H1) : contourne le skip par hash de contenu et le
    cache de vecteurs de symboles — chaque candidat est re-extrait et tous
    ses symboles sont re-embedés avec le contexte embedé courant. Les
    résumés de fichiers et leurs vecteurs ``file_summary`` restent préservés
    quand le contenu est inchangé (``preserved_meta``), comme pour un bump
    ``extractor_version`` : pas de régénération LLM inutile.
    """
    batch_files = max(1, settings.index_batch_files)
    embed_bs = max(1, settings.embed_batch_size)
    total_upserted = 0
    total_embedded = 0
    total_reused = 0
    total_batches = (len(sorted_candidates) + batch_files - 1) // batch_files
    index_start = datetime.now(UTC)
    files_done = 0
    # Log at most ~20 times over a full run (plus on the last batch)
    log_every_batches = max(1, total_batches // 20)
    t_extract_s = 0.0
    t_embed_s = 0.0
    t_write_s = 0.0
    now_iso = datetime.now(UTC).isoformat()

    for batch_no, start_idx in enumerate(range(0, len(sorted_candidates), batch_files), 1):
        if memory_guard is not None:
            memory_guard.check_now("index batch extract")

        batch_paths = sorted_candidates[start_idx : start_idx + batch_files]
        extractions: list[FileExtraction] = []
        cached_vecs_by_file: dict[str, dict[str, bytes]] = {}
        # summaries + vecteurs des fichiers ré-extrayés avec un contenu inchangé
        # (bump d'EXTRACTOR_VERSION) : préservés pour éviter une régénération LLM
        # inutile sur un contenu strictement identique.
        preserved_meta: dict[str, tuple[str, bytes | None]] = {}

        t0 = time.perf_counter()
        for rel_path in batch_paths:
            ext = extract_file(
                settings.repo_dir,
                rel_path,
                allow_generic_text=settings.allow_generic_text,
            )
            if ext is None:
                continue
            existing = conn.execute(
                "SELECT content_hash, extractor_version, language, summary FROM files WHERE path = ?",
                (rel_path,),
            ).fetchone()
            if (
                existing
                and existing["content_hash"] == ext.content_hash
                and existing["extractor_version"] == expected_version_for(existing["language"])
                and not full
                and not reembed_all
            ):
                continue

            if existing and existing["content_hash"] == ext.content_hash and existing["summary"]:
                sv = conn.execute(
                    """
                    SELECT v.embedding
                    FROM vec_item_map m
                    JOIN vec_summaries v ON v.item_id = m.item_id
                    WHERE m.file_path = ? AND m.item_type = 'file_summary'
                    """,
                    (rel_path,),
                ).fetchone()
                preserved_meta[rel_path] = (
                    existing["summary"],
                    sv["embedding"] if sv else None,
                )

            cached: dict[str, bytes] = {}
            if not reembed_all:
                # Lot H1 : pas de réutilisation des vecteurs existants — le
                # texte embedé porte désormais le contexte structurel.
                for vr in conn.execute(
                    """
                    SELECT m.content_hash, v.embedding
                    FROM vec_item_map m
                    JOIN vec_symbols v ON v.item_id = m.item_id
                    WHERE m.file_path = ? AND m.item_type = 'symbol'
                    """,
                    (rel_path,),
                ):
                    cached[vr["content_hash"]] = vr["embedding"]
            cached_vecs_by_file[rel_path] = cached
            extractions.append(ext)
        t_extract_s += time.perf_counter() - t0

        if not extractions:
            continue

        texts_to_embed: list[str] = []
        embed_targets: list[tuple[int, int]] = []
        batch_reused = 0

        for ext_idx, ext in enumerate(extractions):
            cached = cached_vecs_by_file.get(ext.path, {})
            for sym_idx, sym in enumerate(ext.symbols):
                if sym.content_hash in cached:
                    batch_reused += 1
                else:
                    texts_to_embed.append(_build_symbol_embed_text(ext, sym))
                    embed_targets.append((ext_idx, sym_idx))

        computed_vecs: dict[tuple[int, int], bytes] = {}
        if texts_to_embed:
            logger.info(
                "Computing %d symbol embeddings (reused %d)...",
                len(texts_to_embed),
                batch_reused,
            )
            t0 = time.perf_counter()
            vectors = active_embedder.embed_passages(texts_to_embed, batch_size=embed_bs)
            t_embed_now = time.perf_counter() - t0
            t_embed_s += t_embed_now
            logger.info(
                "Embedded %d symbols (batch %d/%d files, %.1f%%) | total embedded=%d reused=%d | %.1f sym/s | elapsed=%.1fs",
                len(texts_to_embed),
                batch_no,
                total_batches,
                100.0 * batch_no / total_batches if total_batches else 100.0,
                total_embedded + len(texts_to_embed),
                total_reused + batch_reused,
                len(texts_to_embed) / t_embed_now if t_embed_now > 0 else 0.0,
                (datetime.now(UTC) - index_start).total_seconds(),
            )
            for target, vec in zip(embed_targets, vectors, strict=True):
                computed_vecs[target] = pack_vector(vec)

        if memory_guard is not None:
            memory_guard.check_now("index batch write")

        t0 = time.perf_counter()
        with conn:
            for ext_idx, ext in enumerate(extractions):
                # Le fichier est ré-écrit, pas supprimé : ses refs commit→fichier
                # du canal intent doivent survivre (sync additif par hash, donc
                # jamais reconstruites une fois purgées).
                _delete_file_data(conn, ext.path, purge_cochanges=False, purge_commit_refs=False)
                conn.execute(
                    """
                    INSERT INTO files(
                        path, content_hash, extractor_version, language, file_role,
                        package_name, class_skeleton, summary, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        content_hash = excluded.content_hash,
                        extractor_version = excluded.extractor_version,
                        language = excluded.language,
                        file_role = excluded.file_role,
                        package_name = excluded.package_name,
                        class_skeleton = excluded.class_skeleton,
                        summary = excluded.summary,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ext.path,
                        ext.content_hash,
                        expected_version_for(ext.language),
                        ext.language,
                        ext.file_role,
                        ext.package_name,
                        ext.class_skeleton,
                        preserved_meta.get(ext.path, (None, None))[0],
                        now_iso,
                    ),
                )
                # Lot F1 : métadonnées de frontmatter YAML (title/source/
                # description...) dans doc_meta ; hiérarchie guide/chapitre
                # reconstruite depuis le chemin (1er puis 2e segment). Si le
                # fichier n'a plus de frontmatter, l'ancienne ligne est purgée.
                if ext.frontmatter:
                    parts = [p for p in ext.path.split("/") if p]
                    extra = {
                        k: v
                        for k, v in ext.frontmatter.items()
                        if k not in ("title", "source", "description")
                    }
                    conn.execute(
                        """
                        INSERT INTO doc_meta(
                            file_path, title, source, description, guide, chapter, extra_json
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(file_path) DO UPDATE SET
                            title = excluded.title,
                            source = excluded.source,
                            description = excluded.description,
                            guide = excluded.guide,
                            chapter = excluded.chapter,
                            extra_json = excluded.extra_json
                        """,
                        (
                            ext.path,
                            ext.frontmatter.get("title"),
                            ext.frontmatter.get("source"),
                            ext.frontmatter.get("description"),
                            parts[0] if len(parts) > 1 else "",
                            parts[1] if len(parts) > 2 else "",
                            json.dumps(extra, ensure_ascii=False) if extra else None,
                        ),
                    )
                else:
                    conn.execute("DELETE FROM doc_meta WHERE file_path = ?", (ext.path,))
                preserved = preserved_meta.get(ext.path)
                conn.execute(
                    """
                    INSERT INTO fts_files(file_path, package_name, summary, skeleton)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        ext.path,
                        ext.package_name,
                        preserved[0] if preserved else "",
                        ext.class_skeleton,
                    ),
                )
                if preserved is not None and preserved[1] is not None:
                    # Re-colle le vecteur de summary préservé (détruit par
                    # _delete_file_data) : même contenu → même résumé valide.
                    mcur = conn.execute(
                        """
                        INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash)
                        VALUES (?, 'file_summary', ?, ?)
                        """,
                        (ext.path, ext.path, f"summary:{len(preserved[0])}"),
                    )
                    conn.execute(
                        """
                        INSERT INTO vec_summaries(item_id, embedding, ref_id, file_path)
                        VALUES (?, ?, ?, ?)
                        """,
                        (mcur.lastrowid, preserved[1], ext.path, ext.path),
                    )

                for imp in ext.imports:
                    conn.execute(
                        "INSERT OR IGNORE INTO file_imports(file_path, imported_symbol) VALUES (?, ?)",
                        (ext.path, imp),
                    )

                for rel in ext.relations:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO type_relations(
                            file_path, source_class, relation, target_type,
                            target_fqn, source_method, line_start
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ext.path,
                            rel.source_class,
                            rel.relation,
                            rel.target_type,
                            rel.target_fqn or None,
                            rel.source_method,
                            rel.line_start,
                        ),
                    )

                for ui in ext.ui_strings:
                    conn.execute(
                        """
                        INSERT INTO ui_strings(file_path, line, kind, key, text)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (ext.path, ui.line, ui.kind, ui.key, ui.text),
                    )
                    conn.execute(
                        "INSERT INTO fts_ui(file_path, kind, key, text) VALUES (?, ?, ?, ?)",
                        (ext.path, ui.kind, ui.key, ui.text),
                    )

                cached = cached_vecs_by_file.get(ext.path, {})
                for sym_idx, sym in enumerate(ext.symbols):
                    cur = conn.execute(
                        """
                        INSERT INTO symbols(
                            file_path, parent_name, name, symbol_type,
                            signature, doc, body_preview, start_line, end_line, content_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ext.path,
                            sym.parent_name,
                            sym.name,
                            sym.symbol_type,
                            sym.signature,
                            sym.doc,
                            sym.body_preview,
                            sym.start_line,
                            sym.end_line,
                            sym.content_hash,
                        ),
                    )
                    sym_id = cur.lastrowid
                    tokens = split_identifier_tokens(
                        f"{ext.path} {sym.parent_name} {sym.name} {sym.signature}"
                    )
                    conn.execute(
                        """
                        INSERT INTO fts_symbols(
                            symbol_id, file_path, parent_name, name, signature, doc, body_preview, tokens
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sym_id,
                            ext.path,
                            sym.parent_name,
                            sym.name,
                            sym.signature,
                            sym.doc,
                            sym.body_preview,
                            tokens,
                        ),
                    )

                    vec_blob = cached.get(sym.content_hash) or computed_vecs.get((ext_idx, sym_idx))
                    if vec_blob is not None:
                        mcur = conn.execute(
                            """
                            INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash)
                            VALUES (?, 'symbol', ?, ?)
                            """,
                            (ext.path, str(sym_id), sym.content_hash),
                        )
                        item_id = mcur.lastrowid
                        conn.execute(
                            """
                            INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path)
                            VALUES (?, ?, ?, ?)
                            """,
                            (item_id, vec_blob, str(sym_id), ext.path),
                        )

        t_write_s += time.perf_counter() - t0

        total_upserted += len(extractions)
        total_embedded += len(texts_to_embed)
        total_reused += batch_reused
        files_done += len(batch_paths)

        # Log at most ~20 times per run (plus the last batch) to avoid noise
        if batch_no % log_every_batches == 0 or batch_no == total_batches:
            elapsed = (datetime.now(UTC) - index_start).total_seconds()
            pct = 100.0 * batch_no / total_batches if total_batches else 100.0
            rate = files_done / elapsed if elapsed > 0 else 0.0
            logger.info(
                "Progress: %d/%d files (%.1f%%) | embedded=%d reused=%d | %.1f files/s | "
                "extract=%.1fs embed=%.1fs write=%.1fs | elapsed=%.1fs | last=%s",
                files_done,
                len(sorted_candidates),
                pct,
                total_embedded,
                total_reused,
                rate,
                t_extract_s,
                t_embed_s,
                t_write_s,
                elapsed,
                batch_paths[-1],
            )

    return _BatchStats(
        upserted_files=total_upserted,
        embedded_symbols=total_embedded,
        reused_symbols=total_reused,
    )


def _finalize_index(
    conn: sqlite3.Connection,
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    last_rev: str | None,
    prev_dirty: set[str],
    current_dirty: set[str],
    emb_dim: int,
    had_changes: bool,
    reindex_fingerprint: str | None = None,
    unindexed_extensions: dict[str, int] | None = None,
) -> int:
    """Apply co-change pairs (if the revision moved) and persist run metadata."""
    cochange_commits: list[list[str]] = []
    if last_rev != head_rev:
        cochange_commits = vcs.cochange_commits(
            last_rev, head_rev, max_files=settings.max_cochange_files
        )

    co_pairs = 0
    if had_changes or last_rev != head_rev or current_dirty != prev_dirty:
        with conn:
            if cochange_commits:
                co_pairs = _apply_co_changes(conn, cochange_commits, settings.max_cochange_files)

            for k, v in (
                ("last_indexed_commit", head_rev),
                # Identity of the indexed repository: lets read commands warn when the
                # index is queried for a different repo (silent wrong-index trap).
                ("repo_root", str(settings.repo_dir.resolve())),
                # Checkout identity (repo URL, or svn root + branch path): detects
                # svn switch and repo swaps that revision numbers alone cannot.
                ("repo_identity", vcs.repository_identity()),
                ("embedding_model", effective_embedding_model(settings)),
                ("embedding_dim", str(emb_dim)),
                ("last_dirty_paths", json.dumps(sorted(current_dirty))),
            ):
                conn.execute(
                    """
                    INSERT INTO meta(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (k, v),
                )

    # E2 : fingerprint written unconditionally (never gated by had_changes /
    # revision / dirty-set comparisons) and only AFTER the work above — a run
    # that crashes mid-index never persists a false "up to date" claim.
    if reindex_fingerprint is not None:
        with conn:
            conn.execute(
                """
                INSERT INTO meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (FINGERPRINT_META_KEY, reindex_fingerprint),
            )

    # Lot H1 : même patron que le fingerprint — écriture inconditionnelle et
    # après le travail, pour qu'un run interrompu ne marque jamais un index
    # hérité comme « à jour » côté contexte embedé. Un index hérité (clé
    # absente) re-embed ses vecteurs de symboles au run suivant ; celui-ci
    # enregistre alors la version courante (migration one-shot).
    with conn:
        conn.execute(
            """
            INSERT INTO meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (EMBED_CONTEXT_META_KEY, str(EMBED_CONTEXT_VERSION)),
        )

    # P1.5 : fingerprint de la config de support — mémorise les règles
    # d'exclusion qui ont produit cet index ; écriture inconditionnelle
    # (même patron que le fingerprint/contexte) pour que le fast-path
    # détecte tout changement de config.
    with conn:
        conn.execute(
            """
            INSERT INTO meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (SUPPORT_FINGERPRINT_META_KEY, _support_fingerprint(settings)),
        )

    # P3 : extensions présentes dans le dépôt mais sans extracteur enregistré —
    # visibilité « ce qui n'est pas indexé » via `stats`. Écrit seulement si
    # fourni ET non vide : le chemin VCS incrémental ne collecte pas (la méta
    # précédente est conservée), et un scan complet sans extension inconnue ne
    # l'écrase pas non plus.
    if unindexed_extensions:
        with conn:
            conn.execute(
                """
                INSERT INTO meta(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (
                    "unindexed_extensions",
                    json.dumps(dict(sorted(unindexed_extensions.items()))),
                ),
            )
    return co_pairs


def get_stats(conn: sqlite3.Connection) -> dict:
    """Return summary counts from the SQLite index."""
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    files_by_role = {
        r["file_role"]: r["cnt"]
        for r in conn.execute("SELECT file_role, COUNT(*) AS cnt FROM files GROUP BY file_role")
    }
    try:
        unindexed_extensions = json.loads(meta["unindexed_extensions"])
        if not isinstance(unindexed_extensions, dict):
            unindexed_extensions = {}
    except (KeyError, TypeError, ValueError):
        unindexed_extensions = {}
    return {
        "repo_root": meta.get("repo_root"),
        "last_indexed_commit": meta.get("last_indexed_commit"),
        "embedding_model": meta.get("embedding_model"),
        "embedding_dim": meta.get("embedding_dim"),
        "files_total": sum(files_by_role.values()),
        "files_by_role": files_by_role,
        "unindexed_extensions": unindexed_extensions,
        "files_summarized": conn.execute(
            "SELECT COUNT(*) FROM files WHERE summary IS NOT NULL"
        ).fetchone()[0],
        "symbols": conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
        "imports": conn.execute("SELECT COUNT(*) FROM file_imports").fetchone()[0],
        "type_relations": conn.execute("SELECT COUNT(*) FROM type_relations").fetchone()[0],
        "ui_strings": conn.execute("SELECT COUNT(*) FROM ui_strings").fetchone()[0],
        "co_changes": conn.execute("SELECT COUNT(*) FROM co_changes").fetchone()[0],
        "commits": conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0],
        "symbol_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'symbol'"
        ).fetchone()[0],
        "summary_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'file_summary'"
        ).fetchone()[0],
        "commit_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'commit'"
        ).fetchone()[0],
    }


def get_storage_stats(conn: sqlite3.Connection, db_path: Path | None = None) -> dict:
    """Storage breakdown of the index DB — P1.6, measurement tool for the
    int8 quantization decision (H5 trigger): how much disk vectors/FTS/text
    actually occupy, plus reclaimable free pages.

    Per-table bytes are approximations (``SUM(LENGTH(CAST(col AS BLOB)))`` per
    column): exact for TEXT/BLOB payloads (summaries, vectors, FTS shadows),
    textual-length for small numeric columns. Virtual tables (fts5/vec0) are
    skipped in favor of their regular shadow tables, which hold the data.
    Diagnostic command: scans every table, so expect seconds on a multi-GB DB.
    """
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0])
    freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0])
    tables: dict[str, dict[str, int]] = {}
    master = conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    for name, sql in master:
        if sql is not None and sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE"):
            continue  # fts5/vec0 : mesurées via leurs shadow tables régulières
        try:
            rows = int(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            columns = [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')]
            nbytes = 0
            for col in columns:
                nbytes += int(
                    conn.execute(
                        f'SELECT COALESCE(SUM(LENGTH(CAST("{col}" AS BLOB))), 0) FROM "{name}"'
                    ).fetchone()[0]
                )
            tables[name] = {"rows": rows, "bytes": nbytes}
        except sqlite3.Error:
            continue  # table illisible (schéma étrange) : ignorée
    out: dict[str, Any] = {
        "page_size": page_size,
        "page_count": page_count,
        "allocated_bytes": page_size * page_count,
        "freelist_pages": freelist,
        "freelist_bytes": freelist * page_size,
        "tables": tables,
    }
    if db_path is not None:
        db_bytes = db_path.stat().st_size if db_path.exists() else 0
        wal_path = Path(str(db_path) + "-wal")
        shm_path = Path(str(db_path) + "-shm")
        wal_bytes = wal_path.stat().st_size if wal_path.exists() else 0
        shm_bytes = shm_path.stat().st_size if shm_path.exists() else 0
        out["db_file_bytes"] = db_bytes
        out["wal_file_bytes"] = wal_bytes
        out["shm_file_bytes"] = shm_bytes
        out["total_file_bytes"] = db_bytes + wal_bytes + shm_bytes
    return out
