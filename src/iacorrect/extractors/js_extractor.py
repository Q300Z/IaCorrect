"""JavaScript / TypeScript extractor for classes, functions, imports, and API routes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

_IMPORT_RE = re.compile(r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)["']([^"']+)["']""")
_CLASS_RE = re.compile(r"^[ \t]*(?:export\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.M)
_FUNC_RE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(([^)]*)\)",
    re.M,
)
_ARROW_RE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?\(([^)]*)\)(?::\s*[^=\n]+?)?\s*=>",
    re.M,
)
_VAR_FUNC_RE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
_PROTO_FUNC_RE = re.compile(
    r"^[ \t]*[A-Za-z_$][A-Za-z0-9_$.]*\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
# CommonJS export assignment (exports.foo = fn / module.exports.foo = fn), the
# dominant pattern in Node.js controllers. The `function` form is already
# caught by _PROTO_FUNC_RE; this adds the arrow form (and TS return types).
# `module.exports = {...}` (object literal) is deliberately NOT matched.
_EXPORTS_ASSIGN_RE = re.compile(
    r"^[ \t]*(?:module\.exports|exports)\.([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)\n]*\)\s*(?::\s*[^=\n]+?)?\s*=>)",
    re.M,
)
# Main CommonJS export as a bare function/arrow (module.exports = (req, res) => ...):
# anonymous, so it is indexed under the file stem like an ESM default export.
# Object-literal assignments (module.exports = {...}) are deliberately excluded.
_CJS_DEFAULT_RE = re.compile(
    r"^[ \t]*module\.exports\s*=\s*(?:async\s+)?(?:function\b|\([^)\n]*\)\s*(?::\s*[^=\n]+?)?\s*=>)",
    re.M,
)
_PROP_FUNC_RE = re.compile(
    r"^[ \t]*([A-Za-z_$][A-Za-z0-9_$]*)\s*:\s*(?:async\s+)?function\s*\(([^)]*)\)",
    re.M,
)
# Object-literal properties holding an arrow function with a block body
# (``installPlugins: async (k) => {``), the dominant shape of plugin-style
# Node.js modules (nginx-proxy-manager: 131 occurrences / 19 files). The
# block-body requirement excludes single-expression arrows and TypeScript
# type members (``onClick: (e: Event) => void;``) that would pollute the
# symbol table with non-function entries.
_OBJECT_ARROW_RE = re.compile(
    r"^[ \t]*([A-Za-z_$][A-Za-z0-9_$]*)\s*:\s*(?:async\s+)?\([^)\n]*\)\s*(?::\s*[^=\n]+?)?\s*=>\s*\{",
    re.M,
)
# Signature on a single line only: the parameter list must not cross a newline,
# otherwise a multi-line call such as watchDebounced(\n ...) is mistaken for a
# method definition (false-positive symbols pollute FTS/vector search).
_METHOD_RE = re.compile(
    r"^[ \t]+(?:(?:async|static|get|set|public|private|protected)[ \t]+)*([A-Za-z_$][A-Za-z0-9_$]*)[ \t]*\([^\n)]*\)[ \t]*(?::[ \t]*[^{\n]+)?[ \t]*\{",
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
# Server-side Express routes. The files declaring them often define no symbols
# at all (``router.route('/').get(...)``), so paths are harvested as searchable
# route strings: direct calls (``router.get('/path', ...)``), mount points
# (``app.use('/tokens', ...)``), chained ``.route('/path')``, and JSDoc head
# lines (``* GET /api/nginx/proxy-hosts``) with their description.
_EXPRESS_ROUTE_RE = re.compile(
    r"\b(router|app)\.(get|post|put|delete|patch|all|use)\s*\(\s*[\"'`]([^\"'`]+)[\"'`]"
)
_ROUTE_CHAIN_RE = re.compile(r"\.route\s*\(\s*[\"'`]([^\"'`]+)[\"'`]")
_JSDOC_BLOCK_RE = re.compile(r"/\*\*(.*?)\*/", re.S)
_JSDOC_ROUTE_HEAD_RE = re.compile(r"\b(GET|POST|PUT|DELETE|PATCH|OPTIONS|HEAD)\s+(/\S*)")
_EXPORT_DEFAULT_RE = re.compile(r"^[ \t]*export\s+default\b", re.M)
_EXPORT_CONST_CALL_RE = re.compile(
    r"^[ \t]*export\s+(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=",
    re.M,
)


# Max lines scanned per block when locating its closing brace. Beyond this the
# span stops at the window end (was an arbitrary +40 fallback: a 300-line
# function used to be reported as 40 lines).
_BLOCK_SCAN_WINDOW = 1000


def _strip_js_noise(text: str) -> str:
    """Blank comments and string/template contents, preserving line structure.

    Returns a string of the same length as ``text`` where the characters of
    comments and literals are replaced with spaces (newlines preserved), so
    brace counting on the result ignores braces appearing inside literals
    (e.g. ``// TODO { fix`` or ``"{ open"``). Template-literal ``${...}``
    interpolations keep their inner code (balanced braces). Limitation:
    regex literals (``/.../``) are not tokenized — an unbalanced brace inside
    a regex would still count (rare; usually balanced, e.g. ``\\d{2,3}``).
    """
    out = list(text)
    n = len(text)
    i = 0
    state = "code"  # code | sq | dq | tpl | line | block
    interp = 0  # ${} nesting depth inside template literals
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                out[i] = " "
                state = "line"
            elif c == "/" and nxt == "*":
                out[i] = " "
                state = "block"
            elif c == "'":
                state = "sq"
            elif c == '"':
                state = "dq"
            elif c == "`":
                state = "tpl"
            elif c == "}" and interp:
                interp -= 1
                state = "tpl"
                out[i] = " "
            i += 1
        elif state == "line":
            if c == "\n":
                state = "code"
            else:
                out[i] = " "
            i += 1
        elif state == "block":
            if c == "*" and nxt == "/":
                out[i + 1] = " "
                i += 1
                state = "code"
            else:
                if c != "\n":
                    out[i] = " "
            i += 1
        else:  # sq | dq | tpl
            if c == "\\":
                out[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    out[i + 1] = " "
                i += 2
                continue
            if state == "tpl":
                if c == "$" and nxt == "{":
                    interp += 1
                    state = "code"
                    out[i] = " "
                    out[i + 1] = " "
                    i += 2
                    continue
                if c == "`":
                    state = "code"
                else:
                    out[i] = " "
            else:
                close = "'" if state == "sq" else '"'
                if c == close:
                    state = "code"
                elif c == "\n":
                    state = "code"  # unterminated string: recover at EOL
                else:
                    out[i] = " "
            i += 1
    return "".join(out)


def _find_block_end_line(lines: list[str], start_idx: int) -> int:
    """1-based line where the block starting at ``start_idx`` (0-based) closes.

    ``lines`` must be noise-stripped (see _strip_js_noise) so braces inside
    literals do not skew the depth counter.
    """
    if start_idx < len(lines) and "=>" in lines[start_idx] and "{" not in lines[start_idx]:
        return start_idx + 1
    depth = 0
    opened = False
    limit = min(len(lines), start_idx + _BLOCK_SCAN_WINDOW)
    for idx in range(start_idx, limit):
        line = lines[idx]
        depth += line.count("{") - line.count("}")
        if "{" in line:
            opened = True
        if opened and depth <= 0:
            return idx + 1
    return limit


def _find_leading_jsdoc(text: str, jsdocs: list[tuple[int, int, str]], match_start: int) -> str:
    """Cleaned JSDoc block immediately above a declaration, if any.

    The block must end right before the match (whitespace-only gap) so a doc
    comment never attaches across intervening code (e.g. the tail of a
    previous function). Returns "" when no JSDoc qualifies.
    """
    best_start = -1
    best_content = ""
    for start, end, content in jsdocs:
        if end > match_start or text[end:match_start].strip():
            continue
        if start > best_start:
            best_start = start
            best_content = content
    if best_start < 0:
        return ""
    cleaned: list[str] = []
    for raw in best_content.splitlines():
        stripped = re.sub(r"^\s*\*?\s?", "", raw).strip()
        if stripped:
            cleaned.append(stripped)
    return "\n".join(cleaned)[:500]


def extract_js_blocks(
    rel_path: str,
    text: str,
    line_offset: int = 0,
    seen_starts: set[int] | None = None,
) -> tuple[list[str], list[ExtractedSymbol], list[ExtractedString]]:
    """Extract JS/TS imports, classes, functions, default/const exports, and routes."""
    lines = text.splitlines()
    cleaned_lines = _strip_js_noise(text).splitlines()
    fname = Path(rel_path).name
    stem = Path(rel_path).stem
    imports = sorted(set(_IMPORT_RE.findall(text)))
    jsdocs = [(m.start(), m.end(), m.group(1)) for m in _JSDOC_BLOCK_RE.finditer(text)]
    symbols: list[ExtractedSymbol] = []
    ui_strings: list[ExtractedString] = []
    used_starts = seen_starts if seen_starts is not None else set()

    for m in _CLASS_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        local_end = _find_block_end_line(cleaned_lines, local_start - 1)
        abs_start = line_offset + local_start
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        doc = _find_leading_jsdoc(text, jsdocs, m.start())
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=m.group(1),
                symbol_type="js_class",
                signature=m.group(0).strip(),
                doc=doc,
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body + "\x00" + doc),
            )
        )
        used_starts.add(abs_start)

    for regex in (
        _FUNC_RE,
        _ARROW_RE,
        _VAR_FUNC_RE,
        _EXPORTS_ASSIGN_RE,
        _PROTO_FUNC_RE,
        _PROP_FUNC_RE,
        _OBJECT_ARROW_RE,
        _METHOD_RE,
    ):
        for m in regex.finditer(text):
            name = m.group(1)
            if regex is _METHOD_RE and name in _JS_CONTROL_KEYWORDS:
                continue
            local_start = text[: m.start()].count("\n") + 1
            abs_start = line_offset + local_start
            if abs_start in used_starts:
                continue
            used_starts.add(abs_start)
            local_end = _find_block_end_line(cleaned_lines, local_start - 1)
            abs_end = line_offset + local_end
            body = "\n".join(lines[local_start - 1 : local_end])
            doc = _find_leading_jsdoc(text, jsdocs, m.start())
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=name,
                    symbol_type="js_function",
                    signature=m.group(0).strip().rstrip("{").strip(),
                    doc=doc,
                    body_preview=body[:1800],
                    start_line=abs_start,
                    end_line=abs_end,
                    content_hash=sha256_text(body + "\x00" + doc),
                )
            )

    for m in _EXPORT_DEFAULT_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        abs_start = line_offset + local_start
        if abs_start in used_starts:
            continue
        used_starts.add(abs_start)
        local_end = _find_block_end_line(cleaned_lines, local_start - 1)
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        sig = lines[local_start - 1].strip() if local_start - 1 < len(lines) else "export default"
        doc = _find_leading_jsdoc(text, jsdocs, m.start())
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=stem,
                symbol_type="js_default_export",
                signature=sig[:260],
                doc=doc,
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body + "\x00" + doc),
            )
        )

    for m in _CJS_DEFAULT_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        abs_start = line_offset + local_start
        if abs_start in used_starts:
            continue
        used_starts.add(abs_start)
        local_end = _find_block_end_line(cleaned_lines, local_start - 1)
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        sig = lines[local_start - 1].strip() if local_start - 1 < len(lines) else "module.exports"
        doc = _find_leading_jsdoc(text, jsdocs, m.start())
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=stem,
                symbol_type="js_default_export",
                signature=sig[:260],
                doc=doc,
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body + "\x00" + doc),
            )
        )

    for m in _EXPORT_CONST_CALL_RE.finditer(text):
        local_start = text[: m.start()].count("\n") + 1
        abs_start = line_offset + local_start
        if abs_start in used_starts:
            continue
        used_starts.add(abs_start)
        local_end = _find_block_end_line(cleaned_lines, local_start - 1)
        abs_end = line_offset + local_end
        body = "\n".join(lines[local_start - 1 : local_end])
        sig = lines[local_start - 1].strip() if local_start - 1 < len(lines) else m.group(0).strip()
        doc = _find_leading_jsdoc(text, jsdocs, m.start())
        symbols.append(
            ExtractedSymbol(
                parent_name=fname,
                name=m.group(1),
                symbol_type="js_export",
                signature=sig[:260],
                doc=doc,
                body_preview=body[:1800],
                start_line=abs_start,
                end_line=abs_end,
                content_hash=sha256_text(body + "\x00" + doc),
            )
        )

    for m in _ROUTE_RE.finditer(text):
        line = line_offset + text[: m.start()].count("\n") + 1
        ui_strings.append(
            ExtractedString(line=line, kind="route", key="ajax", text=m.group(1)[:300])
        )

    for m in _EXPRESS_ROUTE_RE.finditer(text):
        line = line_offset + text[: m.start()].count("\n") + 1
        ui_strings.append(
            ExtractedString(line=line, kind="route", key=m.group(2), text=m.group(3)[:300])
        )

    for m in _ROUTE_CHAIN_RE.finditer(text):
        line = line_offset + text[: m.start()].count("\n") + 1
        ui_strings.append(
            ExtractedString(line=line, kind="route", key="route", text=m.group(1)[:300])
        )

    for m in _JSDOC_BLOCK_RE.finditer(text):
        head = _JSDOC_ROUTE_HEAD_RE.search(m.group(1))
        if head is None:
            continue
        method, path = head.group(1), head.group(2)
        desc_parts: list[str] = []
        for raw in m.group(1)[head.end() :].splitlines():
            cleaned = re.sub(r"^\s*\*?\s*", "", raw).strip()
            if cleaned and not cleaned.startswith("@"):
                desc_parts.append(cleaned)
        desc = " ".join(desc_parts)[:200]
        route_text = f"{method} {path}" + (f" — {desc}" if desc else "")
        line = line_offset + text[: m.start()].count("\n") + 1
        ui_strings.append(
            ExtractedString(line=line, kind="route", key=method.lower(), text=route_text[:300])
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
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"javascript": 4, "typescript": 4}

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
