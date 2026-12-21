"""Two-pass issue analyzer with balanced Repo Map, path-safe reading, and bounded Pass 2 tools."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

from iacorrect.config import Settings, WorkspaceConfig
from iacorrect.db import build_fts_query, connect
from iacorrect.embeddings import make_embedder
from iacorrect.fs_tools import read_source_slice, safe_resolve
from iacorrect.llm import LLMClient, UsageAccumulator
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol, LLMClientProtocol
from iacorrect.retriever import HybridRetriever, RetrievalHit
from iacorrect.workspace import WorkspaceRetriever

_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)\.(?:\s|$)")

_PASS2_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "read_symbol",
            "description": "Read a specific method or class inside a known file from the index.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Relative file path."},
                    "symbol_name": {"type": "string", "description": "Method or class name."},
                    "project": {
                        "type": "string",
                        "description": "Optional project name in multi-project workspaces.",
                    },
                },
                "required": ["file_path", "symbol_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_lines",
            "description": "Read numbered lines from a repository file (max 150 lines).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                    "project": {
                        "type": "string",
                        "description": "Optional project name in multi-project workspaces.",
                    },
                },
                "required": ["file_path", "start_line", "end_line"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_implementations",
            "description": "Find classes/interfaces that implement or extend a given interface/class.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type_name": {
                        "type": "string",
                        "description": "Simple or qualified type name.",
                    },
                },
                "required": ["type_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_references",
            "description": "Find methods/classes referencing an exact symbol name via FTS5.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol_name": {"type": "string"},
                },
                "required": ["symbol_name"],
            },
        },
    },
]


class _SingleProjectBackend:
    """Adapter presenting the same interface as WorkspaceRetriever for single-project mode."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        retriever: HybridRetriever,
        repo_dir: Path,
    ) -> None:
        self.conn = conn
        self.retriever = retriever
        self.repo_dir = repo_dir

    def close(self) -> None:
        self.conn.close()

    def resolve_project_repo(self, project_name: str | None = None) -> Path:
        return self.repo_dir

    def get_skeleton(self, file_path: str, project: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT class_skeleton FROM files WHERE path = ?", (file_path,)
        ).fetchone()
        return str(row["class_skeleton"]) if row and row["class_skeleton"] else None

    def get_best_symbol(self, file_path: str, project: str | None = None) -> dict | None:
        row = self.conn.execute(
            """
            SELECT parent_name, name, symbol_type, start_line, end_line
            FROM symbols
            WHERE file_path = ? AND symbol_type != 'method_chunk'
            ORDER BY
                CASE WHEN symbol_type IN ('method', 'sql_object', 'xml_query', 'jsp_scriptlet', 'js_function', 'rs_function', 'go_function', 'cs_method', 'cs_constructor', 'ex_function', 'ex_macro', 'cpp_function', 'cpp_method', 'cpp_constructor', 'cpp_destructor') THEN 0 ELSE 1 END,
                CASE WHEN name LIKE 'get%' OR name LIKE 'set%' THEN 1 ELSE 0 END,
                LENGTH(body_preview) DESC
            LIMIT 1
            """,
            (file_path,),
        ).fetchone()
        return dict(row) if row else None

    def get_ui_strings(
        self, file_path: str, project: str | None = None, limit: int = 25
    ) -> list[dict]:
        rows = self.conn.execute(
            "SELECT line, kind, key, text FROM ui_strings WHERE file_path = ? LIMIT ?",
            (file_path, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def search_files(self, **kwargs: object) -> list[RetrievalHit]:
        return self.retriever.search_files(**kwargs)  # type: ignore[arg-type]

    def search_symbols(self, **kwargs: object) -> list[RetrievalHit]:
        return self.retriever.search_symbols(**kwargs)  # type: ignore[arg-type]

    def find_implementations(self, type_name: str, limit: int = 12) -> list[dict]:
        return self.retriever.find_implementations(type_name, limit=limit)

    def find_references(self, symbol_name: str, limit: int = 15) -> list[dict]:
        return self.retriever.find_references(symbol_name, limit=limit)

    def get_symbol_location(
        self, file_path: str, symbol_name: str, project: str | None = None
    ) -> list[dict]:
        return self.retriever.get_symbol_location(file_path, symbol_name)


def build_repo_map(conn: sqlite3.Connection, max_lines: int = 110) -> str:
    """Build a balanced multi-module architectural map respecting max_lines."""
    rows = conn.execute(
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

    by_module: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        mod = r["path"].split("/", 1)[0] if "/" in r["path"] else "(root)"
        by_module.setdefault(mod, []).append(r)

    if not by_module:
        return "(empty repository)"

    total_files = sum(len(v) for v in by_module.values())
    mods = sorted(by_module.keys())
    file_budget = max(len(mods), max_lines - len(mods) * 2)
    min_per_mod = min(4, max(1, file_budget // max(1, len(mods) * 2)))

    out: list[str] = []
    for mod in mods:
        if len(out) >= max_lines - 1:
            break
        mod_rows = by_module[mod]
        prop = round(file_budget * (len(mod_rows) / max(1, total_files)))
        quota = min(len(mod_rows), max(min_per_mod, prop))
        out.append(f"### Module: {mod} ({len(mod_rows)} files)")
        shown = 0
        for r in mod_rows[:quota]:
            if len(out) >= max_lines - 1:
                break
            line = f"- {r['path']} ({r['sym_count']} sym)"
            if r["summary"]:
                first_sent = _SENTENCE_SPLIT_RE.split(r["summary"].strip(), maxsplit=1)[0].strip()
                line += f": {first_sent[:110]}"
            out.append(line)
            shown += 1
        if len(mod_rows) > shown and len(out) < max_lines:
            out.append(f"  ... (+{len(mod_rows) - shown} more files in {mod}/)")
    return "\n".join(out[:max_lines])


def _is_range_covered(start_line: int, end_line: int, covered: list[tuple[int, int]]) -> bool:
    return any(cs <= start_line and end_line <= ce for cs, ce in covered)


def _exec_pass2_tool(
    name: str,
    args: dict,
    backend: WorkspaceRetriever | _SingleProjectBackend | HybridRetriever,
    repo_dir: Path | None = None,
) -> str:
    if isinstance(backend, HybridRetriever):
        assert repo_dir is not None
        backend = _SingleProjectBackend(backend.conn, backend, repo_dir)
    if name == "read_symbol":
        fpath = str(args.get("file_path") or "")
        sname = str(args.get("symbol_name") or "")
        project = args.get("project")
        proj_str = str(project) if project else None
        if safe_resolve(backend.resolve_project_repo(proj_str), fpath) is None:
            return f"Error: invalid path '{fpath}'."
        locs = backend.get_symbol_location(fpath, sname, project=proj_str)
        if not locs:
            return f"Symbol '{sname}' not found in '{fpath}'."
        chunks = []
        for loc in locs[:5]:
            loc_proj = loc.get("project") or proj_str
            repo_dir = backend.resolve_project_repo(loc_proj)
            if safe_resolve(repo_dir, loc["file_path"]) is None:
                continue
            code, _, _ = read_source_slice(
                repo_dir, loc["file_path"], loc["start_line"], loc["end_line"]
            )
            proj_tag = f"[{loc_proj}] " if loc_proj else ""
            chunks.append(
                f"### {proj_tag}{loc['file_path']}:{loc['start_line']}-{loc['end_line']} "
                f"[{loc['parent_name']}.{loc['name']}]\n{code}"
            )
        return "\n\n".join(chunks) if chunks else f"Error: invalid path '{fpath}'."

    if name == "read_lines":
        fpath = str(args.get("file_path") or "")
        s = int(args.get("start_line") or 1)
        e = int(args.get("end_line") or (s + 119))
        project = args.get("project")
        proj_str = str(project) if project else None
        repo_dir = backend.resolve_project_repo(proj_str)
        code, _, _ = read_source_slice(repo_dir, fpath, s, e, max_lines=150)
        return code

    if name == "find_implementations":
        tname = str(args.get("type_name") or "")
        impls = backend.find_implementations(tname)
        if not impls:
            return f"No implementations/subclasses found for '{tname}'."
        return "\n".join(
            f"- [{r['project']}] {r['source_class']} {r['relation']} {r['target_type']} ({r['file_path']})"
            if r.get("project")
            else f"- {r['source_class']} {r['relation']} {r['target_type']} ({r['file_path']})"
            for r in impls
        )

    if name == "find_references":
        sname = str(args.get("symbol_name") or "")
        refs = backend.find_references(sname)
        if not refs:
            return f"No references found for '{sname}'."
        return "\n".join(
            f"- [{r['project']}] {r['file_path']}:{r['start_line']}-{r['end_line']} [{r['parent_name']}.{r['name']}]"
            if r.get("project")
            else f"- {r['file_path']}:{r['start_line']}-{r['end_line']} [{r['parent_name']}.{r['name']}]"
            for r in refs
        )

    return f"Unknown tool: {name}"


def analyze_issue(
    issue_text: str,
    settings: Settings,
    top_k: int = 12,
    max_tool_turns: int = 3,
    workspace: WorkspaceConfig | None = None,
    project_name: str | None = None,
    embedder: EmbedderProtocol | None = None,
    llm: LLMClientProtocol | None = None,
    memory_guard: MemoryGuard | None = None,
) -> dict:
    """Pass 1 (Repo Map -> JSON) -> Hybrid Retrieval -> Fresh Read + Skeletons -> Pass 2 (bounded tools)."""
    t0 = time.perf_counter()
    usage = UsageAccumulator()
    if memory_guard is not None:
        memory_guard.check_now("analyze start")

    active_embedder: EmbedderProtocol = (
        embedder
        if embedder is not None
        else make_embedder(
            settings.embedding_model, settings.cache_dir, settings.embedding_url,
            api_key=settings.embedding_api_key,
        )
    )
    own_llm: LLMClient | None = None
    active_llm: LLMClientProtocol
    if llm is None:
        own_llm = LLMClient(
            settings.llm_base_url, settings.llm_model, api_key=settings.llm_api_key
        )
        active_llm = own_llm
    else:
        active_llm = llm

    backend: WorkspaceRetriever | _SingleProjectBackend
    if workspace is not None and project_name is not None:
        backend = WorkspaceRetriever(workspace, project_name, active_embedder)
        repo_map = backend.build_workspace_repo_map()
    else:
        conn = connect(settings.db_path, read_only=True)
        backend = _SingleProjectBackend(
            conn, HybridRetriever(conn, active_embedder), settings.repo_dir
        )
        repo_map = build_repo_map(conn)

    try:
        pass1_system = (
            "Tu es un expert logiciel qui analyse un ticket/bug ou une question d'architecture.\n"
            "À partir du ticket et de la cartographie du projet ci-dessous, produis un objet JSON STRICT "
            "avec les clés suivantes :\n"
            "- kind: 'bug' ou 'question'\n"
            "- problem: résumé court du problème ou de la question en français\n"
            "- intent: objectif fonctionnel/technique\n"
            "- exact_terms: liste de 3 à 8 identifiants exacts possibles (classes, méthodes, champs, tables, routes)\n"
            "- keywords: liste de 5 à 10 mots-clés techniques en anglais pour la recherche BM25\n"
            "- semantic_query: phrase descriptive en anglais résumant le comportement recherché\n"
            "- likely_paths: liste de 1 à 4 sous-dossiers probables"
        )
        pass1_user = f"Ticket:\n{issue_text}\n\nCartographie du dépôt:\n{repo_map}"
        pass1 = active_llm.chat_json(
            system=pass1_system,
            user=pass1_user,
            max_tokens=700,
            disable_thinking=True,
            usage=usage,
        )

        exact_terms = pass1.get("exact_terms") or []
        keywords = pass1.get("keywords") or []
        semantic_query = pass1.get("semantic_query") or issue_text
        likely_paths = pass1.get("likely_paths") or []
        lexical_query = build_fts_query(exact_terms, keywords)
        prebuilt = bool(lexical_query)
        if not lexical_query:
            lexical_query = issue_text

        # Pass-1 prediction wired as a HARD scope on the two main retrieval
        # channels (distinct from the soft likely_paths bonus): a too-narrow
        # prediction never empties the results thanks to the global fallback
        # (scope_min_results). The test channel stays unscoped on purpose —
        # likely_paths points at source folders, tests usually live elsewhere.
        sym_hits: list[RetrievalHit] = backend.search_symbols(
            lexical_query=lexical_query,
            semantic_query=semantic_query,
            top_k=top_k,
            roles=("code", "config"),
            likely_paths=likely_paths,
            search_scope=likely_paths,
            prebuilt_fts=prebuilt,
        )
        file_hits: list[RetrievalHit] = backend.search_files(
            lexical_query=lexical_query,
            semantic_query=semantic_query,
            mode="hybrid_graph",
            top_k=8,
            roles=("code", "config"),
            likely_paths=likely_paths,
            search_scope=likely_paths,
            prebuilt_fts=prebuilt,
        )
        test_hits: list[RetrievalHit] = backend.search_files(
            lexical_query=lexical_query,
            semantic_query=semantic_query,
            mode="hybrid_rrf",
            top_k=5,
            roles=("test",),
            prebuilt_fts=prebuilt,
        )
        test_files = [
            f"[{h.project}] {h.file_path}" if h.project else h.file_path for h in test_hits
        ][:4]

        snippets: list[str] = []
        covered_by_file: dict[tuple[str, str], list[tuple[int, int]]] = {}
        skeleton_added: set[tuple[str, str]] = set()
        budget = 22_000
        used = 0

        def _add_skeleton_header(fp: str, proj: str) -> str:
            key = (proj, fp)
            if key in skeleton_added:
                return ""
            skeleton_added.add(key)
            skel = backend.get_skeleton(fp, project=proj or None)
            if skel:
                return f"#### Squelette `{fp}`\n```java\n{skel[:3800]}\n```\n"
            return ""

        for h in sym_hits:
            proj = h.project
            key = (proj, h.file_path)
            covered = covered_by_file.setdefault(key, [])
            skel_hdr = _add_skeleton_header(h.file_path, proj)

            # Avoid dumping 150-line class body when class_skeleton is already shown
            if h.symbol_type == "class" and (
                skel_hdr or backend.get_skeleton(h.file_path, project=proj or None)
            ):
                if skel_hdr:
                    if used + len(skel_hdr) > budget and snippets:
                        break
                    snippets.append(skel_hdr)
                    used += len(skel_hdr)
                continue

            if _is_range_covered(h.start_line, h.end_line, covered):
                continue
            repo_dir = backend.resolve_project_repo(proj or None)
            code, actual_s, actual_e = read_source_slice(
                repo_dir, h.file_path, h.start_line, h.end_line
            )
            if actual_s > 0 and actual_e >= actual_s:
                covered.append((actual_s, actual_e))
            proj_tag = f"[{proj}] " if proj else ""
            block = (
                f"{skel_hdr}"
                f"### {proj_tag}{h.file_path}:{h.start_line}-{h.end_line} "
                f"[{h.parent_name}.{h.symbol_name}] (sources: {', '.join(h.sources)})\n"
                f"```\n{code}\n```"
            )
            if used + len(block) > budget and snippets:
                break
            snippets.append(block)
            used += len(block)

        represented_files = set(covered_by_file.keys())
        for fh in file_hits:
            proj = fh.project
            if (proj, fh.file_path) in represented_files:
                continue
            row = backend.get_best_symbol(fh.file_path, project=proj or None)
            proj_tag = f"[{proj}] " if proj else ""
            if row:
                skel_hdr = _add_skeleton_header(fh.file_path, proj)
                if row.get("symbol_type") == "class" and (
                    skel_hdr or backend.get_skeleton(fh.file_path, project=proj or None)
                ):
                    if not skel_hdr:
                        continue
                    block = skel_hdr
                else:
                    repo_dir = backend.resolve_project_repo(proj or None)
                    code, _, _ = read_source_slice(
                        repo_dir, fh.file_path, row["start_line"], row["end_line"]
                    )
                    block = (
                        f"{skel_hdr}"
                        f"### {proj_tag}{fh.file_path}:{row['start_line']}-{row['end_line']} "
                        f"[{row['parent_name']}.{row['name']}] (sources: {', '.join(fh.sources)})\n"
                        f"```\n{code}\n```"
                    )
            else:
                ui_rows = backend.get_ui_strings(fh.file_path, project=proj or None, limit=25)
                if not ui_rows:
                    continue
                ui_txt = "\n".join(
                    f"L{u['line']} [{u['kind']}] {u['key']}={u['text']}" for u in ui_rows
                )
                block = f"### {proj_tag}{fh.file_path} (sources: {', '.join(fh.sources)})\n```\n{ui_txt}\n```"

            if used + len(block) > budget:
                break
            snippets.append(block)
            used += len(block)

        is_question = str(pass1.get("kind") or "").lower() == "question"
        common_tool_guidance = (
            f"Tu disposes de 4 outils indexés (`read_symbol`, `read_lines`, `find_implementations`, `find_references`) "
            f"sur un budget de {max_tool_turns} tours max : utilise-les dès qu'une méthode appelée, une surcharge exacte, "
            "un appelant ou une implémentation concrète d'interface manque dans les extraits fournis.\n"
            "RÈGLE STRICTE : Ne devine JAMAIS le corps d'une méthode ou d'une classe que tu n'as pas lue. "
            "Si une méthode n'est visible que dans un squelette ou un appel, lis-la avec `read_symbol` ou `read_lines` "
            "avant d'en décrire le comportement."
        )
        if is_question:
            pass2_system = (
                "Tu es un ingénieur logiciel senior. Réponds à la question technique ci-dessous en te basant "
                "EXCLUSIVEMENT sur les extraits de code fournis ou lus via tes outils (sans rien inventer).\n"
                f"{common_tool_guidance}\n"
                "Structure ta réponse finale en Markdown avec :\n"
                "1. **Flux et classes/fichiers concernés** (cite exactement `chemin/fichier:Lxx-Lyy` et les méthodes)\n"
                "2. **Mécanisme détaillé** (étapes, vérifications, constantes/claims réels)\n"
                "3. **Cas limites / erreurs gérées**\n"
                "4. **Tests associés**"
            )
        else:
            pass2_system = (
                "Tu es un ingénieur logiciel senior. Analyse le ticket ci-dessous en te basant EXCLUSIVEMENT "
                "sur les extraits de code fournis ou lus via tes outils. Vérifie toujours les modificateurs de champs, "
                "les types concrets, les sous-classes et les surcharges exactes avant de proposer un correctif.\n"
                f"{common_tool_guidance}\n"
                "Structure ta réponse finale en Markdown avec :\n"
                "1. **Cause racine / flux concerné** (cite exactement `chemin/fichier:Lxx-Lyy` et les méthodes)\n"
                "2. **Fichiers et méthodes à modifier** (avec une logique de correction qui compile)\n"
                "3. **Risques / effets de bord**\n"
                "4. **Tests à ajouter ou mettre à jour**"
            )

        pass2_user = (
            f"## Ticket\n{issue_text}\n\n"
            f"## Analyse Pass 1\n{pass1}\n\n"
            f"## Tests candidats identifiés\n"
            + ("\n".join(f"- {t}" for t in test_files) if test_files else "- (aucun)")
            + "\n\n## Extraits de code frais & squelettes\n"
            + "\n\n".join(snippets)
        )
        if memory_guard is not None:
            memory_guard.check_now("analyze pass2")

        messages: list[dict] = [
            {"role": "system", "content": pass2_system},
            {"role": "user", "content": pass2_user},
        ]

        tool_calls_count = 0
        tool_trace: list[dict] = []
        diagnosis = ""
        total_turns = max_tool_turns + 1

        for turn in range(total_turns):
            is_last = turn == total_turns - 1
            msg, raw_usage = active_llm.chat_raw(
                messages=messages,
                tools=None if is_last else _PASS2_TOOLS,
                max_tokens=2400,
                temperature=0.1,
                disable_thinking=True,
            )
            usage.add(raw_usage)
            tcalls = msg.get("tool_calls") or []
            if not tcalls or is_last:
                diagnosis = msg.get("content") or ""
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tcalls,
                }
            )
            for tc in tcalls:
                tool_calls_count += 1
                fn = tc.get("function") or {}
                tname = fn.get("name") or ""
                raw_args = fn.get("arguments") or "{}"
                args: dict = {}
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    result_str = _exec_pass2_tool(tname, args, backend)
                except Exception as exc:
                    result_str = f"Error executing tool: {exc}"
                tool_trace.append(
                    {
                        "turn": turn + 1,
                        "tool": tname,
                        "args": args,
                        "result_chars": len(result_str),
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id") or f"p2_call_{tool_calls_count}",
                        "content": result_str,
                    }
                )

            if turn == total_turns - 2:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "Tu as maintenant toutes les informations nécessaires. N'appelle plus "
                            "d'outil et rédige directement ta réponse finale complète en Markdown."
                        ),
                    }
                )

        elapsed_s = round(time.perf_counter() - t0, 2)
        return {
            "pass1": pass1,
            "candidates": [
                {
                    "project": h.project,
                    "file_path": h.file_path,
                    "symbol": f"{h.parent_name}.{h.symbol_name}".strip("."),
                    "start_line": h.start_line,
                    "end_line": h.end_line,
                    "sources": h.sources,
                    "score": round(h.score, 5),
                }
                for h in sym_hits
            ],
            "test_files": test_files,
            "tool_trace": tool_trace,
            "diagnosis": diagnosis,
            "metrics": usage.to_metrics(tool_calls=tool_calls_count, elapsed_s=elapsed_s),
        }
    finally:
        backend.close()
        if own_llm is not None and hasattr(own_llm, "close"):
            own_llm.close()
