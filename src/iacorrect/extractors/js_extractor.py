"""JavaScript / TypeScript extractor for classes, functions, imports, and API routes.

Structural extraction (classes, functions, exports, assignments) is driven by
tree-sitter grammars (``tree_sitter_typescript``, a superset of JavaScript that
also parses JSX variants); imports, JSDoc blocks and route strings keep their
battle-tested regex harvesters.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from pathlib import Path
from typing import ClassVar

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

_JS_LANGUAGE = Language(tree_sitter_typescript.language_typescript())
_TSX_LANGUAGE = Language(tree_sitter_typescript.language_tsx())

_IMPORT_RE = re.compile(r"""(?:import\s+.*?\s+from\s+|require\s*\(\s*)["']([^"']+)["']""")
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

#: Right-hand-side node types that denote a function definition when they sit
#: in a declaration position (declarator, pair, assignment target).
_FUNCTION_NODE_TYPES = frozenset({"function_expression", "arrow_function"})


def _language_for(rel_path: str) -> Language:
    """Grammar selection: TSX parses JSX+TS, the base TS grammar is a JS superset."""
    return _TSX_LANGUAGE if Path(rel_path).suffix.lower() in (".tsx", ".jsx") else _JS_LANGUAGE


def _node_text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def _has_default_export(node: Node) -> bool:
    return any((not child.is_named) and child.type == "default" for child in node.children)


def _decl_start(node: Node) -> Node:
    """Climb export/lexical wrappers so signatures keep their ``export const`` prefix."""
    current = node
    while current.parent is not None and current.parent.type in (
        "export_statement",
        "lexical_declaration",
        "variable_declaration",
    ):
        current = current.parent
    return current


def _arrow_token(arrow: Node) -> Node | None:
    for child in arrow.children:
        if (not child.is_named) and child.type == "=>":
            return child
    return None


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


class _JsWalker:
    """Tree-sitter walk registering declaration symbols in document order."""

    def __init__(self, text: str, rel_path: str, line_offset: int, seen_starts: set[int]) -> None:
        self.text = text
        self.src = text.encode("utf-8")
        self.lines = text.splitlines()
        self.fname = Path(rel_path).name
        self.stem = Path(rel_path).stem
        self.line_offset = line_offset
        self.used_starts = seen_starts
        self.jsdocs = [(m.start(), m.end(), m.group(1)) for m in _JSDOC_BLOCK_RE.finditer(text)]
        # Cumulative byte offset of every character: node offsets are bytes,
        # JSDoc regex offsets are characters.
        self._char_bytes: list[int] = []
        total = 0
        for ch in text:
            self._char_bytes.append(total)
            total += len(ch.encode("utf-8"))
        self.symbols: list[ExtractedSymbol] = []

    # -- registration ---------------------------------------------------------

    def _register(
        self,
        *,
        name: str,
        symbol_type: str,
        signature: str,
        span: Node,
        doc_byte: int,
        dedup: bool = True,
    ) -> None:
        abs_start = self.line_offset + span.start_point.row + 1
        if dedup and abs_start in self.used_starts:
            return
        self.used_starts.add(abs_start)
        local_start = span.start_point.row + 1
        local_end = span.end_point.row + 1
        body = "\n".join(self.lines[local_start - 1 : local_end])
        doc = self._jsdoc_for(doc_byte)
        self.symbols.append(
            ExtractedSymbol(
                parent_name=self.fname,
                name=name,
                symbol_type=symbol_type,
                signature=signature,
                doc=doc,
                body_preview=body[:1800],
                start_line=self.line_offset + local_start,
                end_line=self.line_offset + local_end,
                content_hash=sha256_text(body + "\x00" + doc),
            )
        )

    def _jsdoc_for(self, byte_offset: int) -> str:
        return _find_leading_jsdoc(
            self.text, self.jsdocs, bisect_left(self._char_bytes, byte_offset)
        )

    def _slice(self, start_byte: int, end_byte: int) -> str:
        return self.src[start_byte:end_byte].decode("utf-8", errors="replace").strip()

    # -- walk -------------------------------------------------------------------

    def run(self, root: Node) -> None:
        self._visit(root, None)

    def _visit(self, node: Node, suppress: Node | None) -> None:
        if node is suppress:
            # Direct value of ``export default``: the default-export symbol is
            # already registered, but nested declarations still count.
            for child in node.children:
                self._visit(child, None)
            return
        node_type = node.type
        if node_type == "export_statement":
            self._visit_export(node, suppress)
            return
        handler = getattr(self, f"_on_{node_type}", None)
        if handler is not None:
            handler(node)
        for child in node.children:
            self._visit(child, suppress)

    def _visit_export(self, node: Node, suppress: Node | None) -> None:
        if not _has_default_export(node):
            for child in node.children:
                self._visit(child, suppress)
            return
        value = next((c for c in node.children if c.is_named), None)
        sig = self.lines[node.start_point.row].strip()[:260]
        self._register(
            name=self.stem,
            symbol_type="js_default_export",
            signature=sig,
            span=node,
            doc_byte=node.start_byte,
        )
        for child in node.children:
            self._visit(child, value)

    def _on_class_declaration(self, node: Node) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return
        decl = _decl_start(node)
        self._register(
            name=_node_text(name_node),
            symbol_type="js_class",
            signature=self._slice(decl.start_byte, name_node.end_byte),
            span=node,
            doc_byte=decl.start_byte,
            dedup=False,
        )

    def _on_function_declaration(self, node: Node) -> None:
        self._register_declaration(node)

    def _on_generator_function_declaration(self, node: Node) -> None:
        self._register_declaration(node)

    def _register_declaration(self, node: Node) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            return
        params = node.child_by_field_name("parameters")
        decl = _decl_start(node)
        end_byte = params.end_byte if params is not None else name_node.end_byte
        self._register(
            name=_node_text(name_node),
            symbol_type="js_function",
            signature=self._slice(decl.start_byte, end_byte),
            span=node,
            doc_byte=decl.start_byte,
        )

    def _on_variable_declarator(self, node: Node) -> None:
        name_node = node.child_by_field_name("name")
        value = node.child_by_field_name("value")
        if name_node is None or name_node.type != "identifier" or value is None:
            return
        decl = _decl_start(node)
        if value.type in _FUNCTION_NODE_TYPES:
            self._register_function_value(node, value, decl.start_byte, name=_node_text(name_node))
        ancestor = node.parent
        while ancestor is not None and ancestor.type in (
            "lexical_declaration",
            "variable_declaration",
        ):
            ancestor = ancestor.parent
        if (
            ancestor is not None
            and ancestor.type == "export_statement"
            and not _has_default_export(ancestor)
        ):
            # ``export const/let/var name = <non-function>`` (literal, call, ...).
            sig = self.lines[node.start_point.row].strip()[:260]
            self._register(
                name=_node_text(name_node),
                symbol_type="js_export",
                signature=sig,
                span=node,
                doc_byte=decl.start_byte,
            )

    def _register_function_value(
        self, span: Node, value: Node, start_byte: int, *, name: str
    ) -> None:
        if value.type == "function_expression":
            params = value.child_by_field_name("parameters")
            end_byte = params.end_byte if params is not None else value.end_byte
        else:
            arrow = _arrow_token(value)
            end_byte = arrow.end_byte if arrow is not None else value.end_byte
        self._register(
            name=name,
            symbol_type="js_function",
            signature=self._slice(start_byte, end_byte),
            span=span,
            doc_byte=start_byte,
        )

    def _on_pair(self, node: Node) -> None:
        key = node.child_by_field_name("key")
        value = node.child_by_field_name("value")
        if key is None or value is None or key.type != "property_identifier":
            return
        if value.type not in _FUNCTION_NODE_TYPES:
            return
        if value.type == "arrow_function":
            # Object-literal arrows count only with a block body: single-expression
            # arrows and TS type members would pollute the symbol table.
            body = value.child_by_field_name("body")
            if body is None or body.type != "statement_block":
                return
        self._register_function_value(node, value, key.start_byte, name=_node_text(key))

    def _on_method_definition(self, node: Node) -> None:
        name_node = node.child_by_field_name("name")
        if name_node is None or name_node.type != "property_identifier":
            return
        body = node.child_by_field_name("body")
        end_byte = body.start_byte if body is not None else node.end_byte
        signature = self._slice(node.start_byte, end_byte).rstrip("{").strip()
        self._register(
            name=_node_text(name_node),
            symbol_type="js_function",
            signature=signature,
            span=node,
            doc_byte=node.start_byte,
        )

    def _on_assignment_expression(self, node: Node) -> None:
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        if left is None or right is None or left.type != "member_expression":
            return
        prop = left.child_by_field_name("property")
        obj = left.child_by_field_name("object")
        if prop is None or prop.type != "property_identifier" or obj is None:
            return
        prop_name = _node_text(prop)
        obj_text = _node_text(obj)
        # ``module.exports = fn``: the assignment target itself is module.exports.
        is_exports_target = (
            obj.type == "identifier" and obj_text == "module" and prop_name == "exports"
        )
        # ``module.exports.foo = fn`` / ``exports.foo = fn``.
        is_module_exports_obj = obj.type == "member_expression" and obj_text == "module.exports"
        is_exports_root = obj.type == "identifier" and obj_text == "exports"
        if right.type in _FUNCTION_NODE_TYPES:
            if is_exports_target:
                # ``module.exports = fn``: anonymous main export, indexed under the
                # file stem like an ESM default export. Object literals excluded.
                sig = self.lines[node.start_point.row].strip()[:260]
                self._register(
                    name=self.stem,
                    symbol_type="js_default_export",
                    signature=sig,
                    span=node,
                    doc_byte=node.start_byte,
                )
                return
            if right.type == "function_expression" or is_module_exports_obj or is_exports_root:
                self._register_function_value(node, right, node.start_byte, name=prop_name)


def extract_js_blocks(
    rel_path: str,
    text: str,
    line_offset: int = 0,
    seen_starts: set[int] | None = None,
) -> tuple[list[str], list[ExtractedSymbol], list[ExtractedString]]:
    """Extract JS/TS imports, classes, functions, default/const exports, and routes."""
    imports = sorted(set(_IMPORT_RE.findall(text)))
    parser = Parser(_language_for(rel_path))
    tree = parser.parse(text.encode("utf-8"))
    walker = _JsWalker(
        text, rel_path, line_offset, seen_starts if seen_starts is not None else set()
    )
    walker.run(tree.root_node)
    ui_strings: list[ExtractedString] = []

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

    return imports, walker.symbols, ui_strings


class JsExtractor:
    extensions: tuple[str, ...] = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx")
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
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"javascript": 5, "typescript": 5}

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
