"""Tree-sitter ObjC extractor: interfaces/implementations/protocols as symbols."""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_objc
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

OBJC_LANGUAGE = Language(tree_sitter_objc.language())

_COMMENT_NODES = frozenset({"comment"})
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)
_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)

_IGNORED_TYPES = frozenset(
    {
        "void",
        "int",
        "float",
        "double",
        "char",
        "short",
        "long",
        "unsigned",
        "BOOL",
        "NSInteger",
        "NSUInteger",
        "CGFloat",
        "NSString",
        "NSObject",
        "id",
        "Class",
        "SEL",
        "unichar",
    }
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean_comment(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("///") or s.startswith("/**"):
            s = s[3:].strip()
        elif s.startswith("/*"):
            s = s[2:].strip()
        if s.endswith("*/"):
            s = s[:-2].strip()
        if s.startswith("*"):
            s = s[1:].strip()
        elif s.startswith("//"):
            s = s[2:].strip()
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


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _extract_type_names(node: Node, source_bytes: bytes) -> list[str]:
    """Type names (type_identifier) under ``node``, builtins filtered."""
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
            name = _node_text(n, source_bytes).strip()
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
    if val.startswith("@"):
        val = val[1:].strip()
    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        return val[1:-1].strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1].strip()
    return val.strip()


def _is_inside_throw(node: Node) -> bool:
    cur = node.parent
    while cur is not None:
        if "throw" in cur.type:
            return True
        if cur.type in ("class_interface", "class_implementation", "protocol_declaration"):
            return False
        cur = cur.parent
    return False


class ObjCExtractor:
    extensions: tuple[str, ...] = (".m", ".mm")
    # CocoaPods checkouts ship third-party sources; keep them out of the index.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"Pods"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"objc": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(OBJC_LANGUAGE)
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

        # @implementation blocks mirror their @interface: only emit the class
        # symbol from the implementation when no interface declared it.
        interface_names: set[str] = set()
        for top in root.children:
            if top.type == "class_interface":
                ident = _child_by_type(top, "identifier")
                if ident is not None:
                    interface_names.add(_node_text(ident, source_bytes))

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

        def _header_sig(node: Node, stop_types: frozenset[str]) -> str:
            """Collapsed text of ``node`` up to its first member child."""
            for ch in node.children:
                if ch.type in stop_types:
                    return (
                        _collapse(
                            source_bytes[node.start_byte : ch.start_byte].decode(
                                "utf-8", errors="replace"
                            )
                        )
                        .rstrip("{")
                        .strip()
                    )
            return _collapse(_node_text(node, source_bytes)).rstrip("{").strip()

        def _emit_method_symbol(
            name: str,
            sig: str,
            full_text: str,
            start_l: int,
            end_l: int,
            doc: str,
            parent_name: str,
            class_stack: list[str],
        ) -> None:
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

        def _method_header_types(node: Node, source_bytes: bytes) -> list[str]:
            """Type names in the method header only (signature params/return)."""
            found: list[str] = []
            for ch in node.children:
                if ch.type in ("method_type", "method_parameter"):
                    for t in _extract_type_names(ch, source_bytes):
                        found.append(t)
            return found

        def walk(node: Node, class_stack: list[str]) -> None:
            if node.type == "ERROR":
                return  # grammar hiccup (NS_ENUM et al.): skip the broken subtree

            if node.type == "preproc_include":
                raw = _collapse(_node_text(node, source_bytes))
                skeleton_lines.append(raw)
                for ch in node.children:
                    if ch.type == "system_lib_string":
                        path = _node_text(ch, source_bytes).strip("<>").strip()
                    elif ch.type == "string_literal":
                        path = _unquote_string(_node_text(ch, source_bytes))
                    else:
                        continue
                    if path:
                        imports.append(path)
                return

            if node.type.startswith("preproc_"):
                # #define / #ifdef / ...: skeleton only, truncated.
                skeleton_lines.append(_collapse(_node_text(node, source_bytes))[:160])
                return

            if node.type == "class_interface":
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                qualified = ".".join([*class_stack, cls_name])
                doc = _preceding_comment(node, source_bytes)
                sig = _header_sig(
                    node,
                    frozenset(
                        {"property_declaration", "method_declaration", "instance_variables", "@end"}
                    ),
                )

                # Superclass: identifier right after the `:` token.
                colon_idx: int | None = None
                for i, ch in enumerate(node.children):
                    if ch.type == ":":
                        colon_idx = i
                        break
                if colon_idx is not None:
                    for ch in node.children[colon_idx + 1 :]:
                        if ch.type == "identifier":
                            relations.append(
                                ExtractedRelation(cls_name, "extends", _node_text(ch, source_bytes))
                            )
                            break
                # Protocols: <Protocol> list.
                protos = _child_by_type(node, "parameterized_arguments")
                if protos is not None:
                    for t in _extract_type_names(protos, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "implements", t))

                skeleton_lines.append(sig + " {")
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

            if node.type == "class_implementation":
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                doc = _preceding_comment(node, source_bytes)
                impl_def = _child_by_type(node, "implementation_definition")
                header_end = impl_def.start_byte if impl_def else node.end_byte
                sig = (
                    _collapse(
                        source_bytes[node.start_byte : header_end].decode("utf-8", errors="replace")
                    )
                    .rstrip("{")
                    .strip()
                )

                if cls_name not in interface_names:
                    qualified = ".".join([*class_stack, cls_name])
                    full_text = _node_text(node, source_bytes)
                    skeleton_lines.append(sig + " {")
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
                if cls_name not in interface_names:
                    skeleton_lines.append("}")
                return

            if node.type == "protocol_declaration":
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                qualified = ".".join([*class_stack, cls_name])
                doc = _preceding_comment(node, source_bytes)
                sig = _header_sig(node, frozenset({"method_declaration", "@end"}))

                refs = _child_by_type(node, "protocol_reference_list")
                if refs is not None:
                    for ch in refs.children:
                        if ch.type == "identifier":
                            relations.append(
                                ExtractedRelation(
                                    cls_name, "implements", _node_text(ch, source_bytes)
                                )
                            )

                skeleton_lines.append(sig + " {")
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

            if node.type == "method_declaration":
                # Interface/protocol declaration (no body): skeleton + symbol.
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                sig = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
                parent_name = ".".join(class_stack)
                skeleton_lines.append(f"  {sig};")
                if class_stack:
                    cls_name = class_stack[-1]
                    for t in _method_header_types(node, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "uses_type", t))
                full_text = _node_text(node, source_bytes)
                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type="method",
                        signature=sig,
                        doc="",
                        body_preview=full_text[:2000],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{parent_name}\n{sig}\n\n{full_text}"),
                    )
                )
                return

            if node.type == "method_definition":
                # Implementation method (has a body).
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                body_node = _child_by_type(node, "compound_statement")
                header_end = body_node.start_byte if body_node else node.end_byte
                sig = _collapse(
                    source_bytes[node.start_byte : header_end].decode("utf-8", errors="replace")
                ).strip()
                parent_name = ".".join(class_stack)
                doc = _preceding_comment(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                start_l = node.start_point[0] + 1
                end_l = node.end_point[0] + 1

                skeleton_lines.append(f"  {sig}")

                if class_stack:
                    cls_name = class_stack[-1]
                    for t in _method_header_types(node, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "uses_type", t))

                _emit_method_symbol(
                    name, sig, full_text, start_l, end_l, doc, parent_name, class_stack
                )
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type == "property_declaration":
                raw = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
                skeleton_lines.append(f"  {raw[:160]};")
                if class_stack:
                    cls_name = class_stack[-1]
                    for t in _extract_type_names(node, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "uses_type", t))
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type == "instance_variables":
                for ch in node.children:
                    if ch.type == "instance_variable":
                        skeleton_lines.append(f"  {_collapse(_node_text(ch, source_bytes))[:160]};")
                return

            if node.type == "function_definition":
                # Top-level C function: method symbol, no enclosing class.
                declarator = _child_by_type(node, "function_declarator")
                ident = _child_by_type(declarator, "identifier") if declarator else None
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                body_node = _child_by_type(node, "compound_statement")
                header_end = body_node.start_byte if body_node else node.end_byte
                sig = _collapse(
                    source_bytes[node.start_byte : header_end].decode("utf-8", errors="replace")
                ).strip()
                parent_name = ".".join(class_stack)
                doc = _preceding_comment(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                start_l = node.start_point[0] + 1
                end_l = node.end_point[0] + 1
                skeleton_lines.append(f"{sig}")
                _emit_method_symbol(
                    name, sig, full_text, start_l, end_l, doc, parent_name, class_stack
                )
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
            language="objc",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
