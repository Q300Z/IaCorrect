"""Multi-project workspace retrieval across linked repositories."""

from __future__ import annotations

import contextlib
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from iacorrect.config import (
    ProjectConfig,
    WorkspaceConfig,
    _resolve_default_db,
)
from iacorrect.db import connect
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import (
    HybridRetriever,
    RetrievalHit,
    resolve_allowed_roles,
)
from iacorrect.retriever import annotate_staleness as _annotate_staleness

logger = logging.getLogger(__name__)
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)\.(?:\s|$)")


@dataclass
class _ProjectHandle:
    config: ProjectConfig
    conn: sqlite3.Connection
    retriever: HybridRetriever
    weight: float


class WorkspaceRetriever:
    """Queries primary project (weight 1.0) and transitive dependencies (weight 0.85) in read-only mode."""

    def __init__(
        self,
        workspace: WorkspaceConfig,
        primary_project: str,
        embedder: EmbedderProtocol,
    ) -> None:
        self.workspace = workspace
        self.primary_project = primary_project
        self.embedder = embedder
        self._handles: list[_ProjectHandle] = []
        self._by_name: dict[str, _ProjectHandle] = {}

        chain = workspace.resolve_project_chain(primary_project)
        try:
            for idx, proj in enumerate(chain):
                # db_path épinglé (toml) ou convention v3 2026-12-21
                # (<data_dir>/<name>.db si data_dir explicite, sinon
                # <projet>/.iacorrect/<name>.db) — cohérent avec
                # settings_for_project.
                db_path = proj.db_path or _resolve_default_db(
                    workspace.project_db_dir(proj), proj.name
                )
                if not db_path.exists():
                    raise FileNotFoundError(
                        f"Index database not found for project '{proj.name}': {db_path}"
                    )
                conn = connect(db_path, read_only=True, immutable=workspace.storage_immutable_reads)
                weight = 1.0 if idx == 0 else 0.85
                handle = _ProjectHandle(
                    config=proj,
                    conn=conn,
                    retriever=HybridRetriever(conn, embedder),
                    weight=weight,
                )
                self._handles.append(handle)
                self._by_name[proj.name] = handle
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        for h in self._handles:
            with contextlib.suppress(Exception):
                h.conn.close()
        self._handles.clear()
        self._by_name.clear()

    def __enter__(self) -> WorkspaceRetriever:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def annotate_staleness(self, hits: list[RetrievalHit]) -> int:
        """Flag hits whose file no longer matches its project's indexed snapshot.

        Parity with the single-project search branch (Lot E): workspace
        search spans several databases, so hits are grouped by their
        ``project`` and checked against the DB of that project. A hit whose
        project is unknown cannot be verified and is treated as stale.
        Returns the number of stale hits.
        """
        grouped: dict[str, list[RetrievalHit]] = {}
        for hit in hits:
            grouped.setdefault(hit.project, []).append(hit)
        stale_count = 0
        for name, group in grouped.items():
            handle = self._by_name.get(name)
            if handle is None:
                for hit in group:
                    hit.stale = True
                stale_count += len(group)
                continue
            stale_count += _annotate_staleness(handle.conn, group, handle.config.path)
        return stale_count

    def resolve_project_repo(self, project_name: str | None = None) -> Path:
        """Return repository root Path for project_name (defaults to primary project)."""
        name = project_name or self.primary_project
        handle = self._by_name.get(name)
        if handle is None:
            raise ValueError(f"Project '{name}' is not part of active workspace chain.")
        return handle.config.path

    def get_skeleton(self, file_path: str, project: str | None = None) -> str | None:
        """Return class_skeleton for file_path from the given project (or first matching project)."""
        targets = (
            [self._by_name[project]] if project and project in self._by_name else self._handles
        )
        for h in targets:
            row = h.conn.execute(
                "SELECT class_skeleton FROM files WHERE path = ?", (file_path,)
            ).fetchone()
            if row and row["class_skeleton"]:
                return str(row["class_skeleton"])
        return None

    def get_best_symbol(self, file_path: str, project: str | None = None) -> dict | None:
        """Return the highest-priority non-chunk symbol for file_path."""
        targets = (
            [self._by_name[project]] if project and project in self._by_name else self._handles
        )
        for h in targets:
            row = h.conn.execute(
                """
                SELECT parent_name, name, symbol_type, start_line, end_line
                FROM symbols
                WHERE file_path = ? AND symbol_type != 'method_chunk'
                ORDER BY
                    CASE WHEN symbol_type IN ('method', 'sql_object', 'xml_query', 'jsp_scriptlet', 'js_function') THEN 0 ELSE 1 END,
                    CASE WHEN name LIKE 'get%' OR name LIKE 'set%' THEN 1 ELSE 0 END,
                    LENGTH(body_preview) DESC
                LIMIT 1
                """,
                (file_path,),
            ).fetchone()
            if row:
                d = dict(row)
                d["project"] = h.config.name
                return d
        return None

    def get_ui_strings(
        self, file_path: str, project: str | None = None, limit: int = 25
    ) -> list[dict]:
        """Return ui_strings rows for file_path."""
        targets = (
            [self._by_name[project]] if project and project in self._by_name else self._handles
        )
        for h in targets:
            rows = h.conn.execute(
                "SELECT line, kind, key, text FROM ui_strings WHERE file_path = ? LIMIT ?",
                (file_path, limit),
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        return []

    def search_ui_strings(
        self,
        query: str,
        file_path: str | None = None,
        project: str | None = None,
        limit: int = 25,
    ) -> list[dict]:
        """Keyword search across indexed UI strings in the whole workspace."""
        targets = (
            [self._by_name[project]] if project and project in self._by_name else self._handles
        )
        sql = (
            "SELECT file_path, line, kind, key, text FROM ui_strings "
            "WHERE (text LIKE ? OR key LIKE ?)"
        )
        params: list[object] = [f"%{query}%", f"%{query}%"]
        if file_path:
            sql += " AND file_path = ?"
            params.append(file_path)
        out: list[dict] = []
        for h in targets:
            remaining = limit - len(out)
            if remaining <= 0:
                break
            rows = h.conn.execute(sql + " ORDER BY file_path, line LIMIT ?", (*params, remaining)).fetchall()
            for r in rows:
                d = dict(r)
                d["project"] = h.config.name
                out.append(d)
                if len(out) >= limit:
                    return out
        return out

    def _cross_project_matches(
        self,
        seed_files: list[str],
        dep_handle: _ProjectHandle,
        roles: tuple[str, ...],
    ) -> dict[str, float]:
        """Find files in dep_handle referenced via FQN imports or uses_type from primary seed_files."""
        if not seed_files or not self._handles:
            return {}
        primary_conn = self._handles[0].conn
        dep_ret = dep_handle.retriever
        dep_ret._ensure_type_maps()
        assert dep_ret._fqn_to_files is not None
        assert dep_ret._simple_to_files is not None
        assert dep_ret._pkg_to_files is not None

        ph_roles = ",".join("?" for _ in roles)
        candidates: dict[str, float] = {}

        for sfp in seed_files[:5]:
            for ir in primary_conn.execute(
                "SELECT imported_symbol FROM file_imports WHERE file_path = ?", (sfp,)
            ):
                imp = ir["imported_symbol"]
                if imp.endswith(".*"):
                    for tfp in dep_ret._pkg_to_files.get(imp[:-2], [])[:3]:
                        candidates[tfp] = max(candidates.get(tfp, 0.0), 0.0025 * dep_handle.weight)
                elif imp in dep_ret._fqn_to_files:
                    for tfp in dep_ret._fqn_to_files[imp]:
                        candidates[tfp] = max(candidates.get(tfp, 0.0), 0.004 * dep_handle.weight)

            for tr in primary_conn.execute(
                "SELECT DISTINCT target_type, relation FROM type_relations WHERE file_path = ? AND relation IN ('uses_type', 'calls')",
                (sfp,),
            ):
                tname = tr["target_type"]
                bonus = 0.0036 if tr["relation"] == "calls" else 0.0032
                for tfp in dep_ret._simple_to_files.get(tname, [])[:3]:
                    candidates[tfp] = max(candidates.get(tfp, 0.0), bonus * dep_handle.weight)
                for imp_tr in dep_handle.conn.execute(
                    f"""
                    SELECT t.file_path
                    FROM type_relations t
                    JOIN files f ON f.path = t.file_path
                    WHERE t.target_type = ?
                      AND t.relation IN ('implements', 'extends')
                      AND f.file_role IN ({ph_roles})
                    LIMIT 4
                    """,
                    (tname, *roles),
                ):
                    tfp = imp_tr["file_path"]
                    candidates[tfp] = max(candidates.get(tfp, 0.0), 0.0036 * dep_handle.weight)

        if not candidates:
            return {}
        paths = list(candidates.keys())
        ph = ",".join("?" for _ in paths)
        valid = {
            r["path"]
            for r in dep_handle.conn.execute(
                f"SELECT path FROM files WHERE path IN ({ph}) AND file_role IN ({ph_roles})",
                (*paths, *roles),
            )
        }
        return {fp: sc for fp, sc in candidates.items() if fp in valid}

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
        prebuilt_fts: bool = False,
        search_scope: list[str] | None = None,
        scope_min_results: int = 3,
    ) -> list[RetrievalHit]:
        """Search files across primary and dependency projects with cross-project graph resolution."""
        active_roles = resolve_allowed_roles(include_tests, include_docs, roles)
        all_hits: list[RetrievalHit] = []
        primary_files: list[str] = []
        sprefixes = [p.strip("/") for p in (search_scope or []) if p.strip("/")]

        for idx, h in enumerate(self._handles):
            hits = h.retriever.search_files(
                lexical_query=lexical_query,
                semantic_query=semantic_query,
                mode=mode,
                top_k=top_k,
                include_tests=include_tests,
                include_docs=include_docs,
                roles=roles,
                likely_paths=likely_paths,
                prebuilt_fts=prebuilt_fts,
                search_scope=search_scope,
                scope_min_results=scope_min_results,
            )
            for item in hits:
                item.score *= h.weight
                item.project = h.config.name
            if idx == 0:
                primary_files = [item.file_path for item in hits[:5]]
                all_hits.extend(hits)
            else:
                cross = self._cross_project_matches(primary_files, h, active_roles)
                if sprefixes:
                    cross = {
                        fp: b
                        for fp, b in cross.items()
                        if any(fp == pref or fp.startswith(pref + "/") for pref in sprefixes)
                    }
                by_fp = {item.file_path: item for item in hits}
                for fp, bonus in cross.items():
                    if fp in by_fp:
                        by_fp[fp].score += bonus
                        if "cross_project_graph" not in by_fp[fp].sources:
                            by_fp[fp].sources.append("cross_project_graph")
                    else:
                        hits.append(
                            RetrievalHit(
                                file_path=fp,
                                score=(1.0 / 110.0) * h.weight + bonus,
                                sources=["cross_project_graph"],
                                project=h.config.name,
                            )
                        )
                all_hits.extend(hits)

        all_hits.sort(key=lambda x: x.score, reverse=True)
        return all_hits[:top_k]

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
        prebuilt_fts: bool = False,
        search_scope: list[str] | None = None,
        scope_min_results: int = 3,
    ) -> list[RetrievalHit]:
        """Search symbols across primary and dependency projects with cross-project graph resolution."""
        active_roles = resolve_allowed_roles(include_tests, include_docs, roles)
        all_hits: list[RetrievalHit] = []
        primary_files: list[str] = []
        sprefixes = [p.strip("/") for p in (search_scope or []) if p.strip("/")]

        for idx, h in enumerate(self._handles):
            hits = h.retriever.search_symbols(
                lexical_query=lexical_query,
                semantic_query=semantic_query,
                top_k=top_k,
                include_tests=include_tests,
                include_docs=include_docs,
                roles=roles,
                likely_paths=likely_paths,
                max_per_file=max_per_file,
                max_overloads=max_overloads,
                prebuilt_fts=prebuilt_fts,
                search_scope=search_scope,
                scope_min_results=scope_min_results,
            )
            for item in hits:
                item.score *= h.weight
                item.project = h.config.name
            if idx == 0:
                for item in hits:
                    if item.file_path not in primary_files:
                        primary_files.append(item.file_path)
                        if len(primary_files) >= 5:
                            break
                all_hits.extend(hits)
            else:
                cross = self._cross_project_matches(primary_files, h, active_roles)
                if sprefixes:
                    cross = {
                        fp: b
                        for fp, b in cross.items()
                        if any(fp == pref or fp.startswith(pref + "/") for pref in sprefixes)
                    }
                seen_fps = {item.file_path for item in hits}
                for item in hits:
                    if item.file_path in cross:
                        item.score += cross[item.file_path]
                        if "cross_project_graph" not in item.sources:
                            item.sources.append("cross_project_graph")
                for fp, bonus in sorted(cross.items(), key=lambda x: x[1], reverse=True)[:4]:
                    if fp in seen_fps:
                        continue
                    row = h.conn.execute(
                        """
                        SELECT id AS symbol_id, file_path, parent_name, name, signature, start_line, end_line
                        FROM symbols
                        WHERE file_path = ? AND symbol_type != 'method_chunk'
                        ORDER BY
                            CASE WHEN symbol_type IN ('method', 'sql_object', 'xml_query', 'jsp_scriptlet', 'js_function') THEN 0 ELSE 1 END,
                            CASE WHEN name LIKE 'get%' OR name LIKE 'set%' THEN 1 ELSE 0 END,
                            LENGTH(body_preview) DESC
                        LIMIT 1
                        """,
                        (fp,),
                    ).fetchone()
                    if row:
                        hits.append(
                            RetrievalHit(
                                file_path=fp,
                                score=(1.0 / 110.0) * h.weight + bonus,
                                sources=["cross_project_graph"],
                                symbol_id=int(row["symbol_id"]),
                                symbol_name=row["name"] or "",
                                parent_name=row["parent_name"] or "",
                                signature=row["signature"] or "",
                                start_line=row["start_line"] or 1,
                                end_line=row["end_line"] or 1,
                                project=h.config.name,
                            )
                        )
                all_hits.extend(hits)

        all_hits.sort(key=lambda x: x.score, reverse=True)
        return all_hits[:top_k]

    def find_implementations(self, type_name: str, limit: int = 12) -> list[dict]:
        """Find classes/interfaces extending or implementing type_name across the workspace."""
        out: list[dict] = []
        for h in self._handles:
            for item in h.retriever.find_implementations(type_name, limit=limit):
                item["project"] = h.config.name
                out.append(item)
                if len(out) >= limit:
                    return out
        return out

    def find_references(self, symbol_name: str, limit: int = 15) -> list[dict]:
        """Find exact symbol references across the workspace."""
        out: list[dict] = []
        for h in self._handles:
            for item in h.retriever.find_references(symbol_name, limit=limit):
                item["project"] = h.config.name
                out.append(item)
                if len(out) >= limit:
                    return out
        return out

    def get_symbol_location(
        self, file_path: str, symbol_name: str, project: str | None = None
    ) -> list[dict]:
        """Find line ranges for symbol_name in file_path across matching project(s)."""
        targets = (
            [self._by_name[project]] if project and project in self._by_name else self._handles
        )
        out: list[dict] = []
        for h in targets:
            for item in h.retriever.get_symbol_location(file_path, symbol_name):
                item["project"] = h.config.name
                out.append(item)
                if len(out) >= 5:
                    return out
        return out

    def build_workspace_repo_map(self, max_lines: int = 110) -> str:
        """Build a balanced multi-project architectural map respecting max_lines."""
        if not self._handles:
            return "(empty workspace)"

        sections: list[str] = []
        n_proj = len(self._handles)
        per_proj_budget = max(12, max_lines // n_proj)

        for idx, h in enumerate(self._handles):
            role_tag = "primary" if idx == 0 else "dependency"
            rows = h.conn.execute(
                """
                SELECT
                    f.path,
                    f.package_name,
                    f.summary,
                    COUNT(s.id) AS sym_count
                FROM files f
                LEFT JOIN symbols s ON s.file_path = f.path AND s.symbol_type != 'method_chunk'
                WHERE f.file_role IN ('code', 'config')
                GROUP BY f.path
                ORDER BY sym_count DESC, f.path ASC
                """
            ).fetchall()

            sections.append(f"## Project: {h.config.name} ({role_tag}, {len(rows)} files)")
            if not rows:
                sections.append("(no indexed code files)")
                continue

            by_module: dict[str, list[sqlite3.Row]] = {}
            for r in rows:
                mod = r["path"].split("/", 1)[0] if "/" in r["path"] else "(root)"
                by_module.setdefault(mod, []).append(r)

            mods = sorted(by_module.keys())
            budget = max(len(mods), per_proj_budget - len(mods) * 2 - 1)
            min_per_mod = min(3, max(1, budget // max(1, len(mods) * 2)))
            total_files = len(rows)

            proj_lines: list[str] = []
            for mod in mods:
                if len(proj_lines) >= per_proj_budget - 2:
                    break
                mod_rows = by_module[mod]
                prop = round(budget * (len(mod_rows) / max(1, total_files)))
                quota = min(len(mod_rows), max(min_per_mod, prop))
                proj_lines.append(f"### Module: {mod} ({len(mod_rows)} files)")
                shown = 0
                for r in mod_rows[:quota]:
                    if len(proj_lines) >= per_proj_budget - 1:
                        break
                    line = f"- {r['path']} ({r['sym_count']} sym)"
                    if r["summary"]:
                        first_sent = _SENTENCE_SPLIT_RE.split(r["summary"].strip(), maxsplit=1)[
                            0
                        ].strip()
                        line += f": {first_sent[:100]}"
                    proj_lines.append(line)
                    shown += 1
                if len(mod_rows) > shown and len(proj_lines) < per_proj_budget:
                    proj_lines.append(f"  ... (+{len(mod_rows) - shown} more files in {mod}/)")
            sections.extend(proj_lines)

        return "\n".join(sections[:max_lines])
