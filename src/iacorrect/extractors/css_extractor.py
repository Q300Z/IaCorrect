"""Tree-sitter CSS/SCSS extractor: rule sets as symbols, declarations as skeleton."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

import tree_sitter_css
import tree_sitter_scss
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

_CSS_LANGUAGE = Language(tree_sitter_css.language())
_SCSS_LANGUAGE = Language(tree_sitter_scss.language())

_COMMENT_NODES = frozenset({"comment", "js_comment"})
_IMPORT_KEYWORDS = frozenset({"@import", "@use", "@forward"})
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _language_for(rel_path: str) -> str:
    return "scss" if Path(rel_path).suffix.lower() == ".scss" else "css"


def _clean_comment(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("/*") or s.startswith("//"):
            s = s[2:].strip()
        if s.endswith("*/"):
            s = s[:-2].strip()
        if s:
            lines.append(s)
    return "\n".join(lines).strip()


def _preceding_comment(node: Node, source_bytes: bytes) -> str:
    comments: list[str] = []
    cur = node.prev_sibling
    while cur is not None and cur.type in _COMMENT_NODES:
        comments.append(_clean_comment(_node_text(cur, source_bytes)))
        cur = cur.prev_sibling
    comments.reverse()
    return "\n".join(c for c in comments if c).strip()


def _child_by_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1]
    return val


def _value_text(node: Node, source_bytes: bytes) -> str:
    """Readable text of a declaration value (string, url() call or plain)."""
    if node.type == "string_value":
        return _unquote(_node_text(node, source_bytes))
    if node.type == "call_expression":
        args = _child_by_type(node, "arguments")
        if args is not None:
            parts = [_value_text(ch, source_bytes) for ch in args.children if ch.is_named]
            text = " ".join(p for p in parts if p)
            if text:
                return text
    return " ".join(_node_text(node, source_bytes).split())


def _collect_strings(node: Node, source_bytes: bytes) -> list[tuple[str, int]]:
    """(value, line) of every string/url found under a declaration subtree."""
    found: list[tuple[str, int]] = []

    def visit(n: Node) -> None:
        if n.type == "string_value":
            found.append((_unquote(_node_text(n, source_bytes)), n.start_point[0] + 1))
            return
        if n.type == "call_expression":
            fname = _child_by_type(n, "function_name")
            if fname is not None and _node_text(fname, source_bytes).strip().lower() == "url":
                args = _child_by_type(n, "arguments")
                if args is not None:
                    for ch in args.children:
                        if ch.type == "string_value":
                            found.append(
                                (_unquote(_node_text(ch, source_bytes)), n.start_point[0] + 1)
                            )
                        elif ch.type == "plain_value":
                            found.append(
                                (_node_text(ch, source_bytes).strip(), n.start_point[0] + 1)
                            )
                return
        for ch in n.children:
            visit(ch)

    visit(node)
    return found


class CssExtractor:
    extensions: tuple[str, ...] = (".css", ".scss")
    # Build artifacts of web toolchains (dist/, node_modules/, .next/, .nuxt/,
    # .svelte-kit/) and the .min.css extension are already declared by the JS /
    # Vue extractors and aggregated globally — none specific to CSS/SCSS here.
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"css": 2, "scss": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        language = _language_for(rel_path)
        parser = Parser(_SCSS_LANGUAGE if language == "scss" else _CSS_LANGUAGE)
        source_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        root = tree.root_node

        imports: list[str] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        seen_strings: set[tuple[str, str]] = set()
        skeleton_lines: list[str] = []
        _current_key = "<rule>"

        def _add_ui_strings(val: str, line: int, key: str) -> None:
            val = val.strip()
            if not val or (key, val) in seen_strings:
                return
            kind = None
            if _URL_RE.search(val):
                kind = "route"
            elif len(val) >= 14 and " " in val:
                kind = "literal"
            if kind:
                seen_strings.add((key, val))
                ui_strings.append(ExtractedString(line=line, kind=kind, key=key, text=val[:300]))

        def _decl_line(decl: Node, depth: int) -> str:
            prop = _child_by_type(decl, "property_name")
            prop_txt = _node_text(prop, source_bytes).strip() if prop else "?"
            vals = [
                " ".join(_node_text(ch, source_bytes).split())
                for ch in decl.children
                if ch.is_named and ch.type not in ("property_name", ";")
            ]
            val_txt = " ".join(v for v in vals if v).strip()
            return f"{'  ' * (depth + 1)}{prop_txt}: {val_txt};"[:220]

        def _walk_block(block: Node, depth: int) -> None:
            """Recurse into a { ... } body: declarations become skeleton lines
            (and string sources), nested rules/statements recurse with depth."""
            for ch in block.children:
                if ch.type == "declaration":
                    skeleton_lines.append(_decl_line(ch, depth))
                    for val, line in _collect_strings(ch, source_bytes):
                        _add_ui_strings(val, line, _current_key)
                elif ch.type == "ERROR":
                    continue
                else:
                    walk(ch, depth)

        def walk(node: Node, depth: int = 0) -> None:
            if node.type == "ERROR":
                return  # grammar hiccup (e.g. SCSS `@each ... in a, b`): skip subtree
            indent = "  " * depth

            if node.type == "rule_set":
                selectors = _child_by_type(node, "selectors")
                sel_text = (
                    " ".join(_node_text(selectors, source_bytes).split())
                    if selectors is not None
                    else "<selectors>"
                )
                first_sel = sel_text.split(",")[0].strip()
                doc = _preceding_comment(node, source_bytes)
                block = _child_by_type(node, "block")
                body_end = block.start_byte if block is not None else node.end_byte
                sig = (
                    " ".join(
                        source_bytes[node.start_byte : body_end]
                        .decode("utf-8", errors="replace")
                        .split()
                    )
                    .rstrip("{")
                    .strip()
                )
                skeleton_lines.append(f"{indent}{sel_text} {{")
                if block is not None:
                    nonlocal _current_key
                    prev_key = _current_key
                    _current_key = first_sel or "<rule>"
                    decls = [ch for ch in block.children if ch.type == "declaration"]
                    for decl in decls[:10]:
                        skeleton_lines.append(_decl_line(decl, depth))
                    if len(decls) > 10:
                        skeleton_lines.append(f"{'  ' * (depth + 1)}/* +{len(decls) - 10} more */")
                    for decl in decls:
                        for val, line in _collect_strings(decl, source_bytes):
                            _add_ui_strings(val, line, _current_key)
                    for ch in block.children:
                        if ch.type != "declaration":
                            walk(ch, depth + 1)
                    _current_key = prev_key
                full_text = _node_text(node, source_bytes)
                symbols.append(
                    ExtractedSymbol(
                        parent_name="",
                        name=first_sel or "<rule>",
                        symbol_type="css_rule",
                        signature=sig + " {",
                        doc=doc[:1500],
                        body_preview=full_text[:2000],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{first_sel}\n{sig}\n{doc}\n{full_text}"),
                    )
                )
                skeleton_lines.append(f"{indent}}}")
                return

            if node.type == "media_statement":
                query = " ".join(
                    " ".join(_node_text(ch, source_bytes).split())
                    for ch in node.children
                    if ch.type not in ("block", "@media", "{", "}")
                )
                skeleton_lines.append(f"{indent}@media {query} {{")
                block = _child_by_type(node, "block")
                if block is not None:
                    _walk_block(block, depth + 1)
                skeleton_lines.append(f"{indent}}}")
                return

            if node.type == "at_rule":
                keyword = ""
                for ch in node.children:
                    if ch.type == "at_keyword":
                        keyword = _node_text(ch, source_bytes).strip()
                        break
                skeleton_lines.append(f"{indent}{keyword} {{")
                block = _child_by_type(node, "block")
                if block is not None:
                    _walk_block(block, depth + 1)
                skeleton_lines.append(f"{indent}}}")
                return

            if node.type in ("if_statement", "each_statement", "while_statement", "for_statement"):
                block = _child_by_type(node, "block")
                head_end = block.start_byte if block is not None else node.end_byte
                head = (
                    " ".join(
                        source_bytes[node.start_byte : head_end]
                        .decode("utf-8", errors="replace")
                        .split()
                    )
                    .rstrip("{")
                    .strip()
                )
                skeleton_lines.append(f"{indent}{head} {{")
                if block is not None:
                    _walk_block(block, depth + 1)
                skeleton_lines.append(f"{indent}}}")
                return

            if node.type == "include_statement":
                raw = " ".join(_node_text(node, source_bytes).split())
                skeleton_lines.append(f"{indent}{raw.rstrip(';')};")
                return

            if node.type in ("import_statement", "use_statement", "forward_statement"):
                raw = " ".join(_node_text(node, source_bytes).split())
                for val, _line in _collect_strings(node, source_bytes):
                    if val:
                        imports.append(val)
                skeleton_lines.append(f"{indent}{raw.rstrip(';')};")
                return

            if (
                node.type == "declaration"
                and node.parent is not None
                and node.parent.type == "stylesheet"
            ):
                # Top-level SCSS variable ($a: 10px;) — a CSS custom property
                # inside :root stays a declaration of its rule set.
                raw = " ".join(_node_text(node, source_bytes).split())
                prop = _child_by_type(node, "property_name")
                name = _node_text(prop, source_bytes).strip() if prop else "<var>"
                skeleton_lines.append(f"{indent}{raw.rstrip(';')};")
                symbols.append(
                    ExtractedSymbol(
                        parent_name="",
                        name=name,
                        symbol_type="css_variable",
                        signature=raw.rstrip(";"),
                        doc=_preceding_comment(node, source_bytes)[:1500],
                        body_preview=raw[:2000],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{name}\n{raw}"),
                    )
                )
                return

            for ch in node.children:
                walk(ch, depth)

        _current_key = "<rule>"
        walk(root)
        class_skeleton = "\n".join(skeleton_lines)[:4200]
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language=language,
            file_role=classify_file_role(rel_path),
            package_name="",
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            symbols=symbols,
            ui_strings=ui_strings,
        )
