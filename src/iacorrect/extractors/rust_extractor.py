"""Tree-sitter Rust extractor with AST type relations and compact skeletons.

Reuses the official ``tree-sitter-rust`` grammar from PyPI (same pattern as
``tree_sitter_java``): no hand-rolled parser. Symbol types follow the
per-language prefix convention (``rs_struct``, ``rs_function``, ...).
"""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_rust
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

RUST_LANGUAGE = Language(tree_sitter_rust.language())

#: Item node -> produced ``symbol_type`` (language-prefixed, cf. ``py_class``).
_TYPE_ITEMS: dict[str, str] = {
    "struct_item": "rs_struct",
    "enum_item": "rs_enum",
    "trait_item": "rs_trait",
    "union_item": "rs_union",
}
#: Function definitions and trait method signatures (no body).
_CALLABLE_NODES = frozenset({"function_item", "function_signature_item"})

#: ``doc_comment`` child nodes carry ``///`` / ``//!`` documentation; plain
#: ``//`` comments and block comments are deliberately not captured.
_DOC_COMMENT_TYPE = "doc_comment"

#: Body/list children that terminate an item header (signature).
_BODY_LISTS = frozenset(
    {
        "block",
        "declaration_list",
        "field_declaration_list",
        "enum_variant_list",
    }
)

#: Nodes that bear a type name (parameter, return or field type position).
#: ``primitive_type``/``boolean_type`` are included for traversal but yield
#: nothing after the ``_IGNORED_TYPES`` filter.
_TYPE_NODES = frozenset(
    {
        "type_identifier",
        "scoped_type_identifier",
        "generic_type",
        "reference_type",
        "tuple_type",
        "unit_type",
        "boxed_type",
        "array_type",
        "pointer_type",
        "primitive_type",
        "boolean_type",
        "never_type",
    }
)

_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)
_RAW_STRING_RE = re.compile(r'^r(#*)"(.*?)"\1$', re.S)
_USE_RE = re.compile(r"^\s*(?:pub\s+)?use\s+")

#: Macros whose payload is an error/diagnostic message (UI-string kind
#: ``error``), mirroring the Java ``throw`` heuristic.
_ERROR_MACROS = frozenset(
    {
        "panic",
        "eprintln",
        "assert",
        "assert_eq",
        "assert_ne",
        "anyhow",
        "bail",
        "expect",
        "todo",
        "unimplemented",
    }
)

#: Std enum constructors — ``Ok(..)``, ``Err(..)``, ``Some(..)`` appear
#: everywhere in Rust; recording them as ``calls`` would only add noise
#: (they never resolve against a user-defined type map).
_CALL_DENYLIST = frozenset({"Ok", "Err", "Some"})

#: Primitives and ubiquitous std types — noise for ``uses_type`` relations
#: (mirrors the Java ``_IGNORED_TYPES`` intent: infrastructure, not domain).
_IGNORED_TYPES = frozenset(
    {
        "u8",
        "u16",
        "u32",
        "u64",
        "u128",
        "usize",
        "i8",
        "i16",
        "i32",
        "i64",
        "i128",
        "isize",
        "f32",
        "f64",
        "bool",
        "char",
        "str",
        "String",
        "Vec",
        "Option",
        "Result",
        "HashMap",
        "BTreeMap",
        "HashSet",
        "BTreeSet",
    }
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _child_by_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect the ``///`` / ``//!`` doc comments immediately preceding ``node``.

    ``attribute_item`` siblings (``#[derive(...)]``, ``#[cfg(...)]``, ...) are
    skipped so a doc comment separated from its item by an attribute is still
    captured. Only ``doc_comment`` children count: plain ``//`` comments are
    not documentation.
    """
    docs: list[str] = []
    cur = node.prev_sibling
    while cur is not None and cur.type in ("line_comment", "attribute_item"):
        if cur.type == "line_comment":
            doc_child = _child_by_type(cur, _DOC_COMMENT_TYPE)
            if doc_child is not None:
                txt = _node_text(doc_child, source_bytes).strip()
                if txt:
                    docs.append(txt)
        cur = cur.prev_sibling
    docs.reverse()
    return "\n".join(docs).strip()


def _extract_type_names(
    node: Node, source_bytes: bytes, include_type_args: bool = True
) -> list[str]:
    """Extract clean type names from type nodes, skipping generic argument noise.

    ``scoped_type_identifier`` collapses to its last path segment
    (``std::io::Result`` -> ``Result``), mirroring the Java
    ``scoped_type_identifier`` handling.
    """
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
            name = _node_text(n, source_bytes).strip()
            if name:
                found.append(name)
            return
        if n.type == "scoped_type_identifier":
            last = _node_text(n, source_bytes).split("::")[-1].strip()
            if last:
                found.append(last)
            return
        if n.type == "generic_type":
            for ch in n.children:
                if ch.type in ("type_identifier", "scoped_type_identifier") or (
                    ch.type == "type_arguments" and include_type_args
                ):
                    visit(ch)
            return
        for ch in n.children:
            visit(ch)

    visit(node)
    return [t for t in found if t not in _IGNORED_TYPES]


def _header_end(node: Node, source_bytes: bytes) -> int:
    """Byte offset where the item header ends (body/list/semicolon excluded)."""
    for ch in node.children:
        if ch.type in _BODY_LISTS or ch.type == ";":
            return ch.start_byte
    return node.end_byte


def _item_signature(node: Node, source_bytes: bytes) -> str:
    sig = source_bytes[node.start_byte : _header_end(node, source_bytes)].decode(
        "utf-8", errors="replace"
    )
    return " ".join(sig.split()).rstrip("{").strip()


def _enclosing_callable(node: Node, source_bytes: bytes) -> str:
    """Simple name of the function enclosing ``node`` (``calls`` drill-down).

    Walks up the ancestor chain to the nearest function declaration so a
    ``calls`` relation can record *which* function made the call. Returns ""
    when the node is not inside any function (e.g. a field initializer).
    """
    cur = node.parent
    while cur is not None:
        if cur.type in _CALLABLE_NODES:
            ident = _child_by_type(cur, "identifier")
            if ident is not None:
                return _node_text(ident, source_bytes)
        cur = cur.parent
    return ""


def _is_inside_error_macro(node: Node, source_bytes: bytes) -> bool:
    cur = node.parent
    while cur is not None:
        if cur.type in _CALLABLE_NODES or cur.type in _TYPE_ITEMS:
            return False
        if cur.type == "macro_invocation":
            ident = _child_by_type(cur, "identifier")
            if ident is not None and _node_text(ident, source_bytes).strip() in _ERROR_MACROS:
                return True
        cur = cur.parent
    return False


def _unquote_string(raw: str) -> str:
    """Strip quotes from a (possibly raw) Rust string literal."""
    s = raw.strip()
    m = _RAW_STRING_RE.match(s)
    if m:
        return m.group(2)
    if len(s) >= 2 and s.startswith('"') and s.endswith('"'):
        return s[1:-1]
    return s


class RustExtractor:
    """Tree-sitter extractor for ``.rs`` files (Cargo projects and scripts)."""

    extensions: tuple[str, ...] = (".rs",)
    # Cargo build artifacts and dependency lockfile.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"target"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".lock"})
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"rust": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(RUST_LANGUAGE)
        source_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        root = tree.root_node

        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        seen_strings: set[tuple[int, str]] = set()
        skeleton_lines: list[str] = []

        def walk(node: Node, scope_stack: list[str]) -> None:
            node_type = node.type

            if node_type in _TYPE_ITEMS:
                ident = _child_by_type(node, "type_identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                doc = _preceding_doc(node, source_bytes)
                sig = _item_signature(node, source_bytes)
                indent = "  " * len(scope_stack)
                qualified = ".".join(scope_stack)

                if node_type == "trait_item":
                    # Supertraits: `trait B: Clone + Send` -> B extends Clone/Send.
                    bounds = _child_by_type(node, "trait_bounds")
                    if bounds is not None:
                        for ch in bounds.children:
                            if ch.type in _TYPE_NODES:
                                for tname in _extract_type_names(
                                    ch, source_bytes, include_type_args=False
                                ):
                                    relations.append(ExtractedRelation(name, "extends", tname))

                body_list = (
                    _child_by_type(node, "enum_variant_list")
                    or _child_by_type(node, "field_declaration_list")
                    or _child_by_type(node, "declaration_list")
                )
                if body_list is None:
                    # Tuple struct / unit struct / unit enum: single line.
                    skeleton_lines.append(f"{indent}{sig};")
                    ordered = _child_by_type(node, "ordered_field_declaration_list")
                    if ordered is not None:
                        for ch in ordered.children:
                            if ch.type in _TYPE_NODES:
                                for tname in _extract_type_names(ch, source_bytes):
                                    relations.append(ExtractedRelation(name, "uses_type", tname))
                else:
                    skeleton_lines.append(f"{indent}{sig} {{")
                    if node_type in ("struct_item", "union_item"):
                        for ch in body_list.children:
                            if ch.type == "field_declaration":
                                f_txt = " ".join(_node_text(ch, source_bytes).split())
                                skeleton_lines.append(f"{indent}  {f_txt[:160]};")
                                for fch in ch.children:
                                    if fch.type in _TYPE_NODES:
                                        for tname in _extract_type_names(
                                            fch, source_bytes, include_type_args=True
                                        ):
                                            relations.append(
                                                ExtractedRelation(name, "uses_type", tname)
                                            )
                    elif node_type == "enum_item":
                        for ch in body_list.children:
                            if ch.type == "enum_variant":
                                v_txt = " ".join(_node_text(ch, source_bytes).split())
                                skeleton_lines.append(f"{indent}  {v_txt[:120]},")

                full_text = _node_text(node, source_bytes)
                symbols.append(
                    ExtractedSymbol(
                        parent_name=qualified,
                        name=name,
                        symbol_type=_TYPE_ITEMS[node_type],
                        signature=sig,
                        doc=doc[:1500],
                        body_preview=full_text[:1500],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{qualified}\n{name}\n{sig}\n{doc}\n{full_text}"),
                    )
                )

                scope_stack.append(name)
                for child in node.children:
                    walk(child, scope_stack)
                scope_stack.pop()

                if body_list is not None:
                    skeleton_lines.append(f"{indent}}}")
                return

            if node_type == "impl_item":
                # `impl Repo { ... }` scopes its methods to Repo; the
                # `impl Trait for Repo` form emits a `implements` relation.
                type_idents = [
                    _node_text(ch, source_bytes)
                    for ch in node.children
                    if ch.type == "type_identifier"
                ]
                has_for = any(ch.type == "for" for ch in node.children)
                trait_name = ""
                impl_name = ""
                if has_for and len(type_idents) >= 2:
                    trait_name, impl_name = type_idents[0], type_idents[1]
                elif type_idents:
                    impl_name = type_idents[0]
                if trait_name and impl_name:
                    relations.append(ExtractedRelation(impl_name, "implements", trait_name))

                sig = _item_signature(node, source_bytes)
                indent = "  " * len(scope_stack)
                skeleton_lines.append(f"{indent}{sig} {{")
                if impl_name:
                    scope_stack.append(impl_name)
                for child in node.children:
                    walk(child, scope_stack)
                if impl_name:
                    scope_stack.pop()
                skeleton_lines.append(f"{indent}}}")
                return

            if node_type in _CALLABLE_NODES:
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                parent_name = ".".join(scope_stack)
                owner = parent_name or name
                sig = _item_signature(node, source_bytes)
                doc = _preceding_doc(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                start_l = node.start_point[0] + 1
                end_l = node.end_point[0] + 1
                indent = "  " * len(scope_stack)
                skeleton_lines.append(f"{indent}{sig}")

                # uses_type from parameter and return types (skipped for
                # bodies, which are covered by `calls` and UI strings).
                params = _child_by_type(node, "parameters")
                if params is not None:
                    for tname in _extract_type_names(params, source_bytes):
                        relations.append(ExtractedRelation(owner, "uses_type", tname))
                for ch in node.children:
                    if ch.type in _TYPE_NODES:
                        for tname in _extract_type_names(ch, source_bytes):
                            relations.append(ExtractedRelation(owner, "uses_type", tname))

                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type="rs_function",
                        signature=sig,
                        doc=doc[:1500],
                        body_preview=full_text[:2000],
                        start_line=start_l,
                        end_line=end_l,
                        content_hash=sha256_text(f"{parent_name}\n{sig}\n{doc}\n{full_text}"),
                    )
                )

                if len(full_text) > 2200:
                    fn_lines = full_text.splitlines()
                    chunk_buf: list[str] = []
                    chunk_start = start_l
                    char_acc = 0
                    for offset, fline in enumerate(fn_lines):
                        cur_l = start_l + offset
                        if offset < 35 and char_acc == 0:
                            chunk_start = cur_l + 1
                            continue
                        chunk_buf.append(fline)
                        char_acc += len(fline) + 1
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
                    walk(child, scope_stack)
                return

            if node_type == "macro_definition":
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                doc = _preceding_doc(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                sig = " ".join(full_text.split())
                indent = "  " * len(scope_stack)
                skeleton_lines.append(f"{indent}{sig[:160]}")
                symbols.append(
                    ExtractedSymbol(
                        parent_name=".".join(scope_stack),
                        name=name,
                        symbol_type="rs_macro",
                        signature=sig[:300],
                        doc=doc[:1500],
                        body_preview=full_text[:1500],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(
                            f"{'.'.join(scope_stack)}\n{name}\n{doc}\n{full_text}"
                        ),
                    )
                )
                return

            if node_type == "mod_item":
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                indent = "  " * len(scope_stack)
                skeleton_lines.append(f"{indent}mod {name} {{")
                scope_stack.append(name)
                for child in node.children:
                    walk(child, scope_stack)
                scope_stack.pop()
                skeleton_lines.append(f"{indent}}}")
                return

            if node_type == "use_declaration":
                imp = _USE_RE.sub("", _node_text(node, source_bytes)).rstrip(";").strip()
                imp = " ".join(imp.split())
                if imp:
                    imports.append(imp)
                return

            if node_type == "call_expression":
                # `calls` relation bornée (même heuristique que Java) : l'appel
                # n'est enregistré que quand le premier segment du callee est un
                # identifiant en majuscule (appel associé/statique `Foo::bar()`).
                # Les fonctions de module (`foo::bar()`), les appels de fonction
                # libre (`helper()`) et les méthodes (`self.m()`, `obj.m()`)
                # sont volontairement ignorés. Pas de résolution FQN pour Rust
                # (`target_fqn` vide) : le canal graphe retombe sur le nom simple.
                fn_child = None
                for ch in node.children:
                    if ch.type in ("identifier", "scoped_identifier"):
                        fn_child = ch
                        break
                if fn_child is not None:
                    first_seg = _node_text(fn_child, source_bytes).split("::")[0].strip()
                    if (
                        first_seg
                        and first_seg[0].isupper()
                        and first_seg.replace("_", "").isalnum()
                        and first_seg not in _CALL_DENYLIST
                    ):
                        owner = (
                            scope_stack[-1]
                            if scope_stack
                            else _enclosing_callable(node, source_bytes)
                        )
                        if owner:
                            relations.append(
                                ExtractedRelation(
                                    owner,
                                    "calls",
                                    first_seg,
                                    source_method=_enclosing_callable(node, source_bytes),
                                    line_start=node.start_point[0] + 1,
                                )
                            )
                for child in node.children:
                    walk(child, scope_stack)
                return

            if node_type == "struct_expression":
                # `User { .. }` literal: the constructed type is a use.
                for ch in node.children:
                    if ch.type == "type_identifier":
                        tname = _node_text(ch, source_bytes).strip()
                        if tname and tname not in _IGNORED_TYPES:
                            owner = (
                                scope_stack[-1]
                                if scope_stack
                                else _enclosing_callable(node, source_bytes)
                            )
                            if owner:
                                relations.append(ExtractedRelation(owner, "uses_type", tname))
                        break
                for child in node.children:
                    walk(child, scope_stack)
                return

            if node_type == "string_literal":
                val = _unquote_string(_node_text(node, source_bytes))
                line = node.start_point[0] + 1
                if len(val) >= 8 and (line, val) not in seen_strings:
                    kind = None
                    if _URL_RE.search(val):
                        kind = "route"
                    elif _is_inside_error_macro(node, source_bytes) or (
                        len(val) >= 12 and _ERR_RE.search(val)
                    ):
                        kind = "error"
                    elif len(val) >= 14 and " " in val:
                        kind = "literal"
                    if kind:
                        seen_strings.add((line, val))
                        ui_strings.append(
                            ExtractedString(
                                line=line,
                                kind=kind,
                                key=scope_stack[-1] if scope_stack else "",
                                text=val[:300],
                            )
                        )
                return

            for child in node.children:
                walk(child, scope_stack)

        walk(root, [])
        class_skeleton = "\n".join(skeleton_lines)[:4200]
        # Déduplique par (source, relation, cible, méthode) en gardant la
        # première occurrence (cf. java_extractor.py).
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="rust",
            file_role=classify_file_role(rel_path),
            package_name="",
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
