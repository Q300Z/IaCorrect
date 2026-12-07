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
    r"""(?:\$\.(?:ajax|post|get)|fetch|axios\.(?:get|post|put|delete))\s*\(\s*["'`]([^"'`]+)["'`]""",
    re.I,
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


class JsExtractor:
    extensions = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        lines = text.splitlines()
        fname = Path(rel_path).name
        imports = sorted(set(_IMPORT_RE.findall(text)))
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        seen_starts: set[int] = set()

        for m in _CLASS_RE.finditer(text):
            start_l = text[: m.start()].count("\n") + 1
            end_l = _find_block_end_line(lines, start_l - 1)
            body = "\n".join(lines[start_l - 1 : end_l])
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=m.group(1),
                    symbol_type="js_class",
                    signature=m.group(0).strip(),
                    doc="",
                    body_preview=body[:1800],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(body),
                )
            )
            seen_starts.add(start_l)

        for regex in (_FUNC_RE, _ARROW_RE, _VAR_FUNC_RE, _PROTO_FUNC_RE, _PROP_FUNC_RE, _METHOD_RE):
            for m in regex.finditer(text):
                name = m.group(1)
                if regex is _METHOD_RE and name in _JS_CONTROL_KEYWORDS:
                    continue
                start_l = text[: m.start()].count("\n") + 1
                if start_l in seen_starts:
                    continue
                seen_starts.add(start_l)
                end_l = _find_block_end_line(lines, start_l - 1)
                body = "\n".join(lines[start_l - 1 : end_l])
                symbols.append(
                    ExtractedSymbol(
                        parent_name=fname,
                        name=name,
                        symbol_type="js_function",
                        signature=m.group(0).strip().rstrip("{").strip(),
                        doc="",
                        body_preview=body[:1800],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(body),
                    )
                )

        for m in _ROUTE_RE.finditer(text):
            line = text[: m.start()].count("\n") + 1
            ui_strings.append(
                ExtractedString(line=line, kind="route", key="ajax", text=m.group(1)[:300])
            )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="javascript",
            file_role=classify_file_role(rel_path),
            class_skeleton="\n".join(s.signature for s in symbols)[:1600],
            imports=imports,
            symbols=symbols,
            ui_strings=ui_strings[:200],
        )
