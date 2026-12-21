"""Tree-sitter Dart extractor: classes/enums/mixins as symbols, compact skeletons."""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_dart
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

DART_LANGUAGE = Language(tree_sitter_dart.language())

_TYPE_NODES = frozenset({"class_definition", "enum_declaration", "mixin_declaration"})
_CALLABLE_SIG_NODES = frozenset({"function_signature", "method_signature", "constructor_signature"})
_WRAPPED_SIG_NODES = frozenset(
    {
        "function_signature",
        "getter_signature",
        "setter_signature",
        "factory_constructor_signature",
        "constructor_signature",
    }
)
_CONSTRUCTOR_SIG_NODES = frozenset({"constructor_signature", "factory_constructor_signature"})
_COMMENT_NODES = frozenset({"comment"})
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)
_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)

_IGNORED_TYPES = frozenset(
    {
        "int",
        "double",
        "num",
        "bool",
        "String",
        "Object",
        "dynamic",
        "void",
        "Never",
        "List",
        "Map",
        "Set",
        "Iterable",
        "Future",
        "Stream",
        "Function",
    }
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean_comment(raw: str) -> str:
    lines = []
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("///"):
            s = s[3:].strip()
        elif s.startswith("//"):
            s = s[2:].strip()
        if s.startswith("/*"):
            s = s[2:].strip()
        if s.endswith("*/"):
            s = s[:-2].strip()
        if s.startswith("*"):
            s = s[1:].strip()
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


def _type_name(text: str) -> str:
    """Clean a Dart type reference: strip generics and take the last segment."""
    name = text.split("<")[0].strip().split(".")[-1].strip()
    return name


def _extract_type_names(node: Node, source_bytes: bytes) -> list[str]:
    """Type names (type_identifier) found under ``node``, builtins filtered."""
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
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
    if val[:1] in ("r", "R") and len(val) > 1 and val[1] in "\"'":
        val = val[1:]
    if val.startswith('"""') and val.endswith('"""') and len(val) >= 6:
        return val[3:-3].strip()
    if val.startswith("'''") and val.endswith("'''") and len(val) >= 6:
        return val[3:-3].strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1].strip()
    return val.strip()


def _is_inside_throw(node: Node) -> bool:
    cur = node.parent
    while cur is not None:
        if "throw" in cur.type:
            return True
        if cur.type in _TYPE_NODES or cur.type in _WRAPPED_SIG_NODES:
            return False
        cur = cur.parent
    return False


def _sig_name(node: Node, source_bytes: bytes) -> str:
    """Name of a callable signature node (identifier child, or one level down
    inside a ``method_signature`` wrapper)."""
    direct = _child_by_type(node, "identifier")
    if direct is not None:
        return _node_text(direct, source_bytes)
    for ch in node.children:
        if ch.type in _WRAPPED_SIG_NODES:
            ident = _child_by_type(ch, "identifier")
            if ident is not None:
                return _node_text(ident, source_bytes)
    return ""


def _collect_import_paths(node: Node, source_bytes: bytes) -> list[str]:
    """Unquoted path strings found under an import/export subtree."""
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "string_literal":
            found.append(_unquote_string(_node_text(n, source_bytes)))
            return
        if n.type == "ERROR":
            return
        for ch in n.children:
            visit(ch)

    visit(node)
    return [p for p in found if p]


def _ctor_name(node: Node, source_bytes: bytes, class_stack: list[str]) -> str:
    """Constructor name: signature text up to the first ``(`` (``Base.fromJson``),
    ``factory``/``const`` prefix stripped; falls back to the enclosing class."""
    raw = " ".join(_node_text(node, source_bytes).split())
    name = raw.split("(")[0].strip()
    for kw in ("factory ", "const "):
        if name.startswith(kw):
            name = name[len(kw) :].strip()
    if not name:
        name = class_stack[-1] if class_stack else "<init>"
    return name


class DartExtractor:
    extensions: tuple[str, ...] = (".dart",)
    # Dart toolchain caches (pub, build_runner outputs land in .dart_tool/).
    # Generated sources (*.g.dart via build_runner) are filtered by extension.
    EXCLUDED_DIRS: frozenset[str] = frozenset({".dart_tool"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".g.dart"})
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"dart": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(DART_LANGUAGE)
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

        def _body_extent(node: Node) -> tuple[Node, bytes]:
            """(end_node, source slice) covering signature + following body.

            Dart keeps ``function_body`` as a SIBLING of the signature node;
            the body is folded in so ``body_preview``/chunks span the method.
            """
            cur = node.next_sibling
            if cur is not None and cur.type == "function_body":
                return cur, source_bytes[node.start_byte : cur.end_byte]
            return node, source_bytes[node.start_byte : node.end_byte]

        def walk(node: Node, class_stack: list[str]) -> None:
            if node.type == "ERROR":
                return  # grammar hiccup: skip the broken subtree

            if node.type == "import_or_export":
                raw = " ".join(_node_text(node, source_bytes).split())
                skeleton_lines.append(raw)
                for path in _collect_import_paths(node, source_bytes):
                    imports.append(path)
                return

            if node.type in _TYPE_NODES:
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                qualified = ".".join([*class_stack, cls_name])
                doc = _preceding_comment(node, source_bytes)
                body_node = _child_by_type(node, "class_body") or _child_by_type(node, "enum_body")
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

                if node.type == "class_definition":
                    superclass = _child_by_type(node, "superclass")
                    if superclass is not None:
                        for ch in superclass.children:
                            if ch.type == "type_identifier":
                                for t in _extract_type_names(ch, source_bytes):
                                    relations.append(ExtractedRelation(cls_name, "extends", t))
                            elif ch.type == "mixins":
                                for t in _extract_type_names(ch, source_bytes):
                                    relations.append(ExtractedRelation(cls_name, "uses_type", t))
                    interfaces = _child_by_type(node, "interfaces")
                    if interfaces is not None:
                        for t in _extract_type_names(interfaces, source_bytes):
                            relations.append(ExtractedRelation(cls_name, "implements", t))

                skeleton_lines.append(sig + " {")
                if node.type == "enum_declaration" and body_node is not None:
                    entries = [
                        _node_text(_child_by_type(e, "identifier") or e, source_bytes)
                        for e in body_node.children
                        if e.type == "enum_constant"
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

            if node.type in _CALLABLE_SIG_NODES:
                indent = "  " if class_stack else ""
                # constructor_signature nodes sit inside a `declaration` wrapper;
                # the wrapper skips its own field skeleton (see below).
                if (
                    node.type == "constructor_signature"
                    and node.parent is not None
                    and node.parent.type == "declaration"
                ):
                    name = _ctor_name(node, source_bytes, class_stack)
                    sig = " ".join(_node_text(node, source_bytes).split())
                    full_text = sig
                    parent_name = ".".join(class_stack)
                    skeleton_lines.append(f"{indent}{sig}")
                    symbols.append(
                        ExtractedSymbol(
                            parent_name=parent_name,
                            name=name,
                            symbol_type="constructor",
                            signature=sig,
                            doc="",
                            body_preview=full_text[:2000],
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            content_hash=sha256_text(f"{parent_name}\n{sig}\n\n{full_text}"),
                        )
                    )
                    return

                is_ctor = False
                inner = node
                if node.type == "method_signature":
                    for ch in node.children:
                        if ch.type in _WRAPPED_SIG_NODES:
                            inner = ch
                            break
                    is_ctor = inner.type in _CONSTRUCTOR_SIG_NODES
                if is_ctor:
                    name = _ctor_name(inner, source_bytes, class_stack)
                else:
                    name = _sig_name(node, source_bytes)
                    if not name:
                        name = _sig_name(inner, source_bytes)
                    if not name:
                        name = "<anonymous>"
                end_node, extent = _body_extent(node)
                # Signature line excludes the body (function_body is a sibling).
                sig_line = " ".join(_node_text(node, source_bytes).split())
                full_text = extent.decode("utf-8", errors="replace")
                sym_type = "constructor" if is_ctor else "method"
                parent_name = ".".join(class_stack)
                start_l = node.start_point[0] + 1
                end_l = end_node.end_point[0] + 1

                skeleton_lines.append(f"{indent}{sig_line}")

                if class_stack:
                    cls_name = class_stack[-1]
                    for t in _extract_type_names(node, source_bytes):
                        relations.append(ExtractedRelation(cls_name, "uses_type", t))

                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type=sym_type,
                        signature=sig_line,
                        doc=_preceding_comment(node, source_bytes)[:1500],
                        body_preview=full_text[:2000],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(f"{parent_name}\n{sig_line}\n\n{full_text}"),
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
                                    signature=sig_line,
                                    doc="",
                                    body_preview=chunk_body[:1800],
                                    start_line=chunk_start,
                                    end_line=cur_l,
                                    content_hash=sha256_text(
                                        f"{parent_name}\n{sig_line}\n{chunk_start}-{cur_l}\n{chunk_body}"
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
                                signature=sig_line,
                                doc="",
                                body_preview=chunk_body[:1800],
                                start_line=chunk_start,
                                end_line=end_l,
                                content_hash=sha256_text(
                                    f"{parent_name}\n{sig_line}\n{chunk_start}-{end_l}\n{chunk_body}"
                                ),
                            )
                        )
                return

            if node.type == "declaration":
                # Class fields / top-level typed declarations: skeleton + uses_type.
                # Local variables inside function bodies are left to the walk.
                # A `declaration` wrapping a method/constructor signature is NOT a
                # field: the callable branch below emits the symbol & skeleton line.
                wraps_callable = any(
                    ch.type in _WRAPPED_SIG_NODES or ch.type == "constructor_signature"
                    for ch in node.children
                )
                if (
                    not wraps_callable
                    and node.parent is not None
                    and node.parent.type in ("class_body", "program")
                ):
                    eq_byte: int | None = None
                    for ch in node.children:
                        if ch.type == "=":
                            eq_byte = ch.start_byte
                            break
                        if ch.type == "initialized_identifier_list":
                            for sub in ch.children:
                                if sub.type == "=":
                                    eq_byte = sub.start_byte
                                    break
                            if eq_byte is not None:
                                break
                    if eq_byte is not None:
                        raw_field = source_bytes[node.start_byte : eq_byte].decode(
                            "utf-8", errors="replace"
                        )
                    else:
                        raw_field = _node_text(node, source_bytes)
                    f_txt = " ".join(raw_field.split()) + ";"
                    skeleton_lines.append(f"  {f_txt[:160]}")
                    if class_stack and node.parent.type == "class_body":
                        cls_name = class_stack[-1]
                        type_id = _child_by_type(node, "type_identifier")
                        if type_id is not None:
                            for t in _extract_type_names(type_id, source_bytes):
                                relations.append(ExtractedRelation(cls_name, "uses_type", t))
                for ch in node.children:
                    walk(ch, class_stack)
                return

            if node.type in ("initialized_identifier_list", "static_final_declaration_list"):
                # Top-level `var x = 1` / `final`/`const` declarations: skeleton only.
                if node.parent is not None and node.parent.type == "program":
                    raw = " ".join(_node_text(node, source_bytes).split())
                    skeleton_lines.append(f"{raw[:160]};")
                return

            if node.type == "string_literal":
                _add_ui_string(node, _node_text(node, source_bytes), class_stack)
                return

            for ch in node.children:
                walk(ch, class_stack)

        class_stack: list[str] = []
        walk(root, class_stack)
        class_skeleton = "\n".join(skeleton_lines)[:4200]
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="dart",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
