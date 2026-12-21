"""Unindexed OpenCode-style exploration agent using standard filesystem/grep tools."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.extractors import default_excluded_dirs
from iacorrect.fs_tools import read_source_slice, safe_resolve
from iacorrect.llm import LLMClient, UsageAccumulator

TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and subdirectories in a repository directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative path from repository root (default '.').",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "glob_files",
            "description": "Find files matching a glob pattern (e.g. '**/*Token*.java').",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Glob pattern relative to repository root.",
                    }
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "Case-insensitive regex search across tracked repository files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": "Regex pattern to search for.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional relative subdirectory to restrict search (default '.').",
                    },
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read numbered lines from a file in the repository (max 150 lines per call).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Relative file path from repository root.",
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "1-based start line (default 1).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "1-based end line (default 120).",
                    },
                },
                "required": ["path"],
            },
        },
    },
]


_DEFAULT_EXCLUDED_DIRS = default_excluded_dirs()


def _exec_tool(
    repo_dir: Path,
    name: str,
    args: dict,
    excluded_dirs: frozenset[str] = _DEFAULT_EXCLUDED_DIRS,
) -> str:
    if name == "list_dir":
        rel = str(args.get("path") or ".")
        target = safe_resolve(repo_dir, rel)
        if target is None or not target.is_dir():
            return f"Error: directory not found: {rel}"
        entries = []
        for p in sorted(target.iterdir(), key=lambda x: (not x.is_dir(), x.name)):
            if p.name in excluded_dirs:
                continue
            suffix = "/" if p.is_dir() else ""
            entries.append(f"{p.name}{suffix}")
            if len(entries) >= 80:
                entries.append("... (truncated at 80 entries)")
                break
        return "\n".join(entries) if entries else "(empty directory)"

    if name == "glob_files":
        pattern = str(args.get("pattern") or "")
        if not pattern:
            return "Error: pattern is required"
        matches: list[str] = []
        for p in sorted(repo_dir.glob(pattern)):
            if not p.is_file():
                continue
            rel = p.relative_to(repo_dir).as_posix()
            if any(part in excluded_dirs for part in Path(rel).parts):
                continue
            matches.append(rel)
            if len(matches) >= 50:
                matches.append("... (truncated at 50 matches)")
                break
        return "\n".join(matches) if matches else "No files matched."

    if name == "grep":
        pattern = str(args.get("pattern") or "")
        rel = str(args.get("path") or ".")
        if not pattern:
            return "Error: pattern is required"
        target = safe_resolve(repo_dir, rel)
        if target is None or not target.exists():
            return f"Error: path not found: {rel}"

        cmd = ["git", "-C", str(repo_dir), "grep", "-n", "-I", "-i", "-E", "--", pattern, rel]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode not in (0, 1):
            # git grep: 0 = match, 1 = no match; >= 2 = fatal error
            # (invalid regex returns 128) -> retry as fixed string.
            cmd = ["git", "-C", str(repo_dir), "grep", "-n", "-I", "-i", "-F", "--", pattern, rel]
            res = subprocess.run(cmd, capture_output=True, text=True)
        lines = [line[:200] for line in res.stdout.splitlines() if line.strip()]
        if not lines:
            return "No matches found."
        if len(lines) > 40:
            lines = [*lines[:40], f"... ({len(lines) - 40} more matches truncated)"]
        return "\n".join(lines)

    if name == "read_file":
        rel = str(args.get("path") or "")
        start_line = max(1, int(args.get("start_line") or 1))
        end_line = int(args.get("end_line") or (start_line + 119))
        code, _, _ = read_source_slice(repo_dir, rel, start_line, end_line, max_lines=150)
        return code

    return f"Error: unknown tool '{name}'"


def explore_unindexed(
    issue_text: str,
    settings: Settings,
    max_turns: int = 12,
) -> dict:
    """Explore the repository without any index using OpenCode-style tools."""
    t0 = time.perf_counter()
    usage = UsageAccumulator()
    llm = LLMClient(
        settings.llm_base_url,
        settings.llm_model,
        api_key=settings.llm_api_key,
        reasoning_effort=settings.reasoning_effort,
    )

    system_prompt = (
        "Tu es un ingénieur Java senior qui explore un dépôt inconnu (sans index préalable) "
        "à l'aide des outils list_dir, glob_files, grep et read_file.\n"
        "Explore efficacement le dépôt pour répondre au ticket/question ci-dessous, "
        "puis arrête d'appeler des outils dès que tu as lu le code pertinent.\n"
        "Structure ta réponse finale en Markdown avec :\n"
        "1. **Cause racine / flux concerné** (cite exactement `chemin/fichier.java:Lxx-Lyy` et les méthodes)\n"
        "2. **Fichiers et méthodes à modifier** (avec la logique de correction)\n"
        "3. **Risques / effets de bord**\n"
        "4. **Tests à ajouter ou mettre à jour**"
    )
    messages: list[dict] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": f"## Ticket\n{issue_text}"},
    ]

    tool_trace: list[dict] = []
    files_read: list[str] = []
    tool_calls_count = 0
    final_text = ""

    for turn in range(max_turns):
        is_last_turn = turn == max_turns - 1
        if is_last_turn and tool_calls_count > 0:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Limite d'appels d'outils atteinte. N'appelle plus aucun outil et "
                        "rédige immédiatement ta réponse finale complète en Markdown basée sur "
                        "le code que tu as déjà lu."
                    ),
                }
            )
        msg, raw_usage = llm.chat_raw(
            messages=messages,
            tools=None if is_last_turn else TOOLS,
            max_tokens=1800,
            temperature=0.1,
            disable_thinking=True,
        )
        usage.add(raw_usage)

        tcalls = msg.get("tool_calls") or []
        if not tcalls or is_last_turn:
            final_text = msg.get("content") or ""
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
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception as exc:
                args = {}
                result_str = f"Error parsing JSON arguments: {exc}"
            else:
                if tname == "read_file" and args.get("path"):
                    rp = str(args["path"])
                    if rp not in files_read:
                        files_read.append(rp)
                try:
                    result_str = _exec_tool(
                        settings.repo_dir,
                        tname,
                        args,
                        excluded_dirs=settings.excluded_dirs,
                    )
                except Exception as exc:
                    result_str = f"Error executing tool '{tname}': {exc}"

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
                    "tool_call_id": tc.get("id") or f"call_{tool_calls_count}",
                    "content": result_str,
                }
            )

    if hasattr(llm, "close"):
        llm.close()
    elapsed_s = round(time.perf_counter() - t0, 2)
    return {
        "diagnosis": final_text,
        "tool_trace": tool_trace,
        "files_read": files_read,
        "metrics": usage.to_metrics(tool_calls=tool_calls_count, elapsed_s=elapsed_s),
    }
