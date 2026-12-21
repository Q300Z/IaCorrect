"""Tree-sitter Kotlin extractor: classes/objects as symbols, compact skeletons."""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_kotlin
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

KOTLIN_LANGUAGE = Language(tree_sitter_kotlin.language())

_TYPE_NODES = frozenset({"class_declaration", "object_declaration"})
_COMMENT_NODES = frozenset({"line_comment", "block_comment", "multi_line_comment"})
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)
_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)

_IGNORED_TYPES = frozenset(
    {
        "Int",
        "Long",
        "Short",
        "Byte",
        "Double",
        "Float",
        "Boolean",
        "Char",
        "String",
        "Any",
        "Unit",
        "Nothing",
        "Number",
        "List",
        "MutableList",
        "ArrayList",
        "Set",
        "MutableSet",
        "HashSet",
        "Map",
        "MutableMap",
        "HashMap",
        "Iterable",
        "Collection",
        "Function",
    }
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean_comment(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("/**"):
            s = s[3:].strip()
        elif s.startswith("/*"):
            s = s[2:].strip()
        if s.endswith("*/"):
            s = s[:-2].strip()
        if s.startswith("*"):
            s = s[1:].strip()
        elif s.startswith("//"):
            s = s[2:].strip()
        if s and not s.startswith("@author"):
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


def _type_name(text: str) -> str:
    """Clean a Kotlin type reference: strip generics, take the last segment."""
    name = text.split("<")[0].strip().split(".")[-1].strip()
    return name


def _extract_type_names(node: Node, source_bytes: bytes) -> list[str]:
    """Type names (user_type / type_identifier) under ``node``, builtins filtered."""
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type in ("user_type", "type_identifier"):
            name = _type_name(_node_text(n, source_bytes))
            if name and name not in _IGNORED_TYPES:
                found.append(name)
            return
        if n.type == "ERROR":
            return
        for ch in n.children:
            visit(ch)

    visit(node)
    return found


def _unquote_string(val: str) -> str:
    val = val.strip()
    if val.startswith('"""') and val.endswith('"""') and len(val) >= 6:
        return val[3:-3].strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1].strip()
    return val.strip()


def _is_inside_throw(node: Node) -> bool:
    cur = node.parent
    while cur is not None:
        if "throw" in cur.type:
            return True
        if cur.type in _TYPE_NODES or cur.type == "function_declaration":
            return False
        cur = cur.parent
    return False


class KotlinExtractor:
    extensions: tuple[str, ...] = (".kt",)
    # Build artifacts of Gradle/Maven toolchains (build/, .gradle/, .mvn/) are
    # already declared by the Java extractor and aggregated globally.
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"kotlin": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(KOTLIN_LANGUAGE)
        source_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        root = tree.root_node

        package_name = ""
        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        seen_strings: set[tuple[int, str]] = set()
        skeleton_lines: list[str] = []

        def _add_ui_string(node: Node, val: str, stack: list[str]) -> None:
            val = _unquote_string(val)
            line = node.start_point[0] + 1
            if not val or len(val) < 8 or (line, val) in seen_strings:
                return
            kind = None
            if _URL_RE.search(val):
                kind = "route"
            elif _is_inside_throw(node) or (len(val) >= 12 and _ERR_RE.search(val)):
                kind = "error"
            elif len(val) >= 14 and " " in val:
                kind = "literal"
            if kind:
                seen_strings.add((line, val))
                ui_strings.append(
                    ExtractedString(
                        line=line,
                        kind=kind,
                        key=".".join(stack),
                        text=val[:300],
                    )
                )

        def walk(node: Node, class_stack: list[str]) -> None:
            if node.type == "ERROR":
                return  # grammar hiccup: skip the broken subtree

            if node.type == "package_header":
                qid = _child_by_type(node, "qualified_identifier")
                if qid is not None:
                    pkg = _node_text(qid, source_bytes).strip()
                    if pkg:
                        nonlocal package_name
                        package_name = pkg
                        skeleton_lines.append(f"package {pkg}")
                return

            if node.type == "import":
                raw = " ".join(_node_text(node, source_bytes).split())
                qid = _child_by_type(node, "qualified_identifier")
                if qid is not None:
                    imp = _node_text(qid, source_bytes).strip()
                    if any(ch.type == "*" for ch in node.children):
                        imp += ".*"
                    if imp:
                        imports.append(imp)
                        skeleton_lines.append(raw)
                return

            if node.type in _TYPE_NODES:
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                qualified = ".".join([*class_stack, cls_name])
                doc = _preceding_comment(node, source_bytes)
                body_node = _child_by_type(node, "class_body") or _child_by_type(
                    node, "enum_class_body"
                )
                header_end = body_node.start_byte if body_node else node.end_byte
                sig = (
                    " ".join(
                        source_bytes[node.start_byte : header_end]
                        .decode("utf-8", errors="replace")
                        .split()
                    )
                    .rstrip("{")
                    .strip()
                )

                if node.type == "class_declaration":
                    delegation = _child_by_type(node, "delegation_specifiers")
                    if delegation is not None:
                        for spec in delegation.children:
                            if spec.type != "delegation_specifier":
                                continue
                            ctor = _child_by_type(spec, "constructor_invocation")
                            if ctor is not None:
                                # `: Base()` — superclass constructor call → extends
                                base = (
                                    " ".join(_node_text(ctor, source_bytes).split())
                                    .split("(")[0]
                                    .strip()
                                )
                                base = base.split(".")[-1]
                                if base:
                                    relations.append(ExtractedRelation(cls_name, "extends", base))
                            else:
                                # `: Runnable` — bare type → implements
                                for t in _extract_type_names(spec, source_bytes):
                                    relations.append(ExtractedRelation(cls_name, "implements", t))

                skeleton_lines.append(sig + " {")
                if body_node is not None and body_node.type == "enum_class_body":
                    entries = [
                        _node_text(_child_by_type(e, "identifier") or e, source_bytes)
                        for e in body_node.children
                        if e.type == "enum_entry"
                    ]
                    if entries:
                        skeleton_lines.append(
                            "  " + ", ".join(entries[:12]) + (" ..." if len(entries) > 12 else "")
                        )
                full_text = _node_text(node, source_bytes)
                symbols.append(
                    ExtractedSymbol(
                        parent_name=".".join(class_stack),
                        name=cls_name,
                        symbol_type="class",
                        signature=sig,
                        doc=doc[:1500],
                        body_preview=full_text[:1500],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{qualified}\n{sig}\n{doc}\n{full_text}"),
                    )
                )
                for child in node.children:
                    walk(child, [*class_stack, cls_name])
                skeleton_lines.append("}")
                return

            if node.type == "function_declaration":
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                parent_name = ".".join(class_stack)
                body_node = _child_by_type(node, "function_body")
                header_end = body_node.start_byte if body_node else node.end_byte
                sig = (
                    " ".join(
                        source_bytes[node.start_byte : header_end]
                        .decode("utf-8", errors="replace")
                        .split()
                    )
                    .rstrip("{")
                    .strip()
                )
                doc = _preceding_comment(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                start_l = node.start_point[0] + 1
                end_l = node.end_point[0] + 1

                skeleton_lines.append(f"  {sig}")

                if class_stack:
                    cls_name = class_stack[-1]
                    for t in _extract_type_names(node, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "uses_type", t))

                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type="method",
                        signature=sig,
                        doc=doc[:1500],
                        body_preview=full_text[:2000],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(f"{parent_name}\n{sig}\n{doc}\n{full_text}"),
                    )
                )

                if len(full_text) > 2200:
                    method_lines = full_text.splitlines()
                    chunk_buf: list[str] = []
                    chunk_start = start_l
                    char_acc = 0
                    for offset, mline in enumerate(method_lines):
                        cur_l = start_l + offset
                        if offset < 35 and char_acc == 0:
                            chunk_start = cur_l + 1
                            continue
                        chunk_buf.append(mline)
                        char_acc += len(mline) + 1
                        if char_acc >= 1600:
                            chunk_body = "\n".join(chunk_buf)
                            symbols.append(
                                ExtractedSymbol(
                                    parent_name=parent_name,
                                    name=name,
                                    symbol_type="method_chunk",
                                    signature=sig,
                                    doc="",
                                    body_preview=chunk_body[:1800],
                                    start_line=chunk_start,
                                    end_line=cur_l,
                                    content_hash=sha256_text(
                                        f"{parent_name}\n{sig}\n{chunk_start}-{cur_l}\n{chunk_body}"
                                    ),
                                )
                            )
                            chunk_buf = []
                            chunk_start = cur_l + 1
                            char_acc = 0
                    if chunk_buf and char_acc >= 120:
                        chunk_body = "\n".join(chunk_buf)
                        symbols.append(
                            ExtractedSymbol(
                                parent_name=parent_name,
                                name=name,
                                symbol_type="method_chunk",
                                signature=sig,
                                doc="",
                                body_preview=chunk_body[:1800],
                                start_line=chunk_start,
                                end_line=end_l,
                                content_hash=sha256_text(
                                    f"{parent_name}\n{sig}\n{chunk_start}-{end_l}\n{chunk_body}"
                                ),
                            )
                        )
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type == "property_declaration":
                # Class-level properties only (Java field parity): local `val`s
                # inside function bodies are left to the walk.
                if node.parent is not None and node.parent.type in ("class_body", "source_file"):
                    eq_byte: int | None = None
                    for ch in node.children:
                        if ch.type == "=":
                            eq_byte = ch.start_byte
                            break
                    var_decl = _child_by_type(node, "variable_declaration")
                    if eq_byte is None and var_decl is not None:
                        for ch in var_decl.children:
                            if ch.type == "=":
                                eq_byte = ch.start_byte
                                break
                    if eq_byte is not None:
                        raw_prop = source_bytes[node.start_byte : eq_byte].decode(
                            "utf-8", errors="replace"
                        )
                    else:
                        raw_prop = _node_text(node, source_bytes)
                    p_txt = " ".join(raw_prop.split()) + ";"
                    skeleton_lines.append(f"  {p_txt[:160]}")
                    if class_stack:
                        cls_name = class_stack[-1]
                        for t in _extract_type_names(node, source_bytes):
                            relations.append(ExtractedRelation(cls_name, "uses_type", t))
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type == "string_literal":
                _add_ui_string(node, _node_text(node, source_bytes), class_stack)
                return

            for ch in node.children:
                walk(ch, class_stack)

        walk(root, [])
        class_skeleton = "\n".join(skeleton_lines)[:4200]
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="kotlin",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
