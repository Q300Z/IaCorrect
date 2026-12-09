"""JavaScript / TypeScript extractor for classes, functions, imports, and API routes."""

from __future__ import annotations

import re
from pathlib import Path

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

_IMPORT_RE = re.compile(r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)["']([^"']+)["']""")
_CLASS_RE = re.compile(r"^\s*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.M)
_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)",
    re.M,
)
_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*=>",
    re.M,
)
_VAR_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
_PROTO_FUNC_RE = re.compile(
    r"^\s*[A-Za-z_$][A-Za-z0-9_$.]*\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
_PROP_FUNC_RE = re.compile(
    r"^\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*:\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
_METHOD_RE = re.compile(
    r"^\s+(?:(?:async|static|get|set|public|private|protected)\s+)*([A-Za-z_$][A-Za-z0-9_$]*)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{",
    re.M,
)
_JS_CONTROL_KEYWORDS = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "catch",
        "with",
        "else",
        "return",
        "throw",
        "typeof",
        "delete",
        "new",
    }
)
_ROUTE_RE = re.compile(
    r"""(?:\$\.(?:ajax|post|get)|(?:\$?fetch|useFetch|useLazyFetch|useAsyncData)|axios\.(?:get|post|put|delete))\s*\(\s*["'`]([^"'`]+)["'`]""",
    re.I,
)
_EXPORT_DEFAULT_RE = re.compile(r"^\s*export\s+default\b", re.M)
_EXPORT_CONST_CALL_RE = re.compile(
    r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=",
    re.M,
)


def _find_block_end_line(lines: list[str], start_idx: int) -> int:
    if start_idx < len(lines) and "=>" in lines[start_idx] and "{" not in lines[start_idx]:
        return start_idx + 1
    depth = 0
    opened = False
    for idx in range(start_idx, min(len(lines), start_idx + 250)):
        line = lines[idx]
        depth += line.count("{") - line.count("}")
        if "{" in line:
            opened = True
        if opened and depth <= 0:
            return idx + 1
    return min(len(lines), start_idx + 40)


def extract_js_blocks(
    rel_path: str,
    text: str,
    line_offset: int = 0,
    seen_starts: set[int] | None = None,
) -> tuple[list[str], list[ExtractedSymbol], list[ExtractedString]]:
    """Extract JS/TS imports, classes, functions, default/const exports, and routes."""
    lines = text.splitlines()
    fname = Path(rel_path).name
    stem = Path(rel_path).stem
    imports = sorted(set(_IMPORT_RE.findall(text)))
    symbols: list[ExtractedSymbol] = []
    ui_strings: list[ExtractedString] = []
    used_starts = seen_starts if seen_starts is not None else set()

    for m in _CLASS_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        local_end = _find_block_end_line(lines, local_start - 1)
        abs_start = line_offset + local_start
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=m.group(1),
                symbol_type="js_class",
                signature=m.group(0).strip(),
                doc="",
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body),
            )
        )
        used_starts.add(abs_start)

    for regex in (_FUNC_RE, _ARROW_RE, _VAR_FUNC_RE, _PROTO_FUNC_RE, _PROP_FUNC_RE, _METHOD_RE):
        for m in regex.finditer(text):
            name = m.group(1)
            if regex is _METHOD_RE and name in _JS_CONTROL_KEYWORDS:
                continue
            local_start = text[: m.start()].count("\n") + 1
            abs_start = line_offset + local_start
            if abs_start in used_starts:
                continue
            used_starts.add(abs_start)
            local_end = _find_block_end_line(lines, local_start - 1)
            abs_end = line_offset + local_end
            body = "\n".join(lines[local_start - 1 : local_end])
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=name,
                    symbol_type="js_function",
                    signature=m.group(0).strip().rstrip("{").strip(),
                    doc="",
                    body_preview=body[:1800],
                    start_line=abs_start,
                    end_line=abs_end,
                    content_hash=sha256_text(body),
                )
            )

    for m in _EXPORT_DEFAULT_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        abs_start = line_offset + local_start
        if abs_start in used_starts:
            continue
        used_starts.add(abs_start)
        local_end = _find_block_end_line(lines, local_start - 1)
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        sig = lines[local_start - 1].strip() if local_start - 1 < len(lines) else "export default"
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=stem,
                symbol_type="js_default_export",
                signature=sig[:260],
                doc="",
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body),
            )
        )

    for m in _EXPORT_CONST_CALL_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        abs_start = line_offset + local_start
        if abs_start in used_starts:
            continue
        used_starts.add(abs_start)
        local_end = _find_block_end_line(lines, local_start - 1)
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        sig = lines[local_start - 1].strip() if local_start - 1 < len(lines) else m.group(0).strip()
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=m.group(1),
                symbol_type="js_export",
                signature=sig[:260],
                doc="",
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body),
            )
        )

    for m in _ROUTE_RE.finditer(text):
        line = line_offset + text[: m.start()].count("\n") + 1
        ui_strings.append(
            ExtractedString(line=line, kind="route", key="ajax", text=m.group(1)[:300])
        )

    return imports, symbols, ui_strings


class JsExtractor:
    extensions = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
    # Build outputs of the JS/TS toolchain (bundlers, frameworks, test runners).
    EXCLUDED_DIRS: frozenset[str] = frozenset(
        {
            "node_modules",
            "dist",
            "build",
            ".next",
            ".nuxt",
            ".output",
            ".svelte-kit",
            ".turbo",
        }
    )
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".min.js", ".min.css"})

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        imports, symbols, ui_strings = extract_js_blocks(rel_path, text)
        lang = "typescript" if rel_path.lower().endswith((".ts", ".tsx")) else "javascript"

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language=lang,
            file_role=classify_file_role(rel_path),
            class_skeleton="\n".join(s.signature for s in symbols)[:1600],
            imports=imports,
            symbols=symbols,
            ui_strings=ui_strings[:200],
        )
