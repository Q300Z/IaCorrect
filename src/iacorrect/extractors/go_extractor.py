"""Tree-sitter Go extractor with AST type relations and compact skeletons.

Reuses the official ``tree-sitter-go`` grammar from PyPI (same pattern as
``rust_extractor.py``): no hand-rolled parser. Symbol types follow the
per-language prefix convention (``go_struct``, ``go_function``, ...).

Go-specific notes:

- Interfaces are implemented *implicitly*: the language has no
  ``implements`` clause, so no ``implements`` relation is emitted. Embedded
  interfaces (``type A interface { io.Reader }``) emit ``extends``.
- Methods are declared at package level with a receiver
  (``func (r *Repo) Save(...)``): ``parent_name`` and the ``calls`` /
  ui-string attribution use the receiver's base type.
- Doc comments are plain ``comment`` siblings (the grammar does not attach
  them to declarations); only immediately-preceding, adjacent comments are
  captured (Go convention: a blank line breaks the doc association).
- Type parameters (``[T any]``) are excluded from ``uses_type`` targets.
"""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_go
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

GO_LANGUAGE = Language(tree_sitter_go.language())

#: Nodes that bear a type name (parameter, return or field type position).
#: Primitives are included for traversal but yield nothing after the
#: ``_IGNORED_TYPES`` filter.
_TYPE_NODES = frozenset(
    {
        "type_identifier",
        "qualified_type",
        "generic_type",
        "pointer_type",
        "array_type",
        "slice_type",
        "map_type",
        "struct_type",
        "interface_type",
        "channel_type",
        "function_type",
    }
)

_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)

#: Calls whose payload is an error/diagnostic message (UI-string kind
#: ``error``), mirroring the Java ``throw`` / Rust ``panic!`` heuristics.
_ERROR_CALLEES = frozenset({"panic", "Errorf", "Fatalf", "Fatal"})

#: Go primitives — noise for ``uses_type`` relations (mirrors the Rust
#: ``_IGNORED_TYPES`` intent: infrastructure, not domain).
_IGNORED_TYPES = frozenset(
    {
        "string",
        "bool",
        "byte",
        "rune",
        "error",
        "any",
        "comparable",
        "int",
        "int8",
        "int16",
        "int32",
        "int64",
        "uint",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "uintptr",
        "float32",
        "float64",
        "complex64",
        "complex128",
    }
)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _child_by_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _strip_comment_markers(txt: str) -> str:
    """Drop ``//`` or ``/* */`` markers from a raw Go comment."""
    s = txt.strip()
    if s.startswith("//"):
        s = s[2:]
    elif s.startswith("/*"):
        s = s[2:]
        if s.endswith("*/"):
            s = s[:-2]
    return s.strip()


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect the ``//`` comments immediately preceding ``node``.

    The Go grammar does not attach comments to declarations, so comments are
    found by walking ``prev_sibling``. Only adjacent comments count (Go
    convention: a blank line between the comment and the declaration breaks
    the doc association).
    """
    docs: list[str] = []
    cur = node.prev_sibling
    expected_end_line = node.start_point[0]  # 0-based
    while cur is not None and cur.type == "comment":
        if cur.end_point[0] != expected_end_line - 1:
            break
        txt = _strip_comment_markers(_node_text(cur, source_bytes))
        if txt:
            docs.append(txt)
        expected_end_line = cur.start_point[0]
    docs.reverse()
    return "\n".join(docs).strip()


def _extract_type_names(
    node: Node, source_bytes: bytes, include_type_args: bool = True
) -> list[str]:
    """Extract clean type names from type nodes, skipping generic noise.

    ``qualified_type`` collapses to its last segment (``time.Duration`` ->
    ``Duration``), mirroring the Rust ``scoped_type_identifier`` handling.
    """
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
            name = _node_text(n, source_bytes).strip()
            if name:
                found.append(name)
            return
        if n.type == "qualified_type":
            last = _node_text(n, source_bytes).split(".")[-1].strip()
            if last:
                found.append(last)
            return
        if n.type == "generic_type":
            for ch in n.children:
                if ch.type == "type_identifier" or (
                    ch.type == "type_argument_list" and include_type_args
                ):
                    visit(ch)
            return
        for ch in n.children:
            visit(ch)

    visit(node)
    return [t for t in found if t not in _IGNORED_TYPES]


def _type_parameter_names(node: Node, source_bytes: bytes) -> frozenset[str]:
    """Names declared in a ``[T any, ...]`` type_parameter_list (if any)."""
    params = _child_by_type(node, "type_parameter_list")
    names: set[str] = set()
    if params is None:
        return frozenset()
    for ch in params.children:
        if ch.type == "type_parameter_declaration":
            ident = ch.child_by_field_name("name") or _child_by_type(ch, "identifier")
            if ident is not None:
                names.add(_node_text(ident, source_bytes).strip())
    return frozenset(names)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _func_signature(node: Node, source_bytes: bytes) -> str:
    """``func (r *Repo) Save(tok Token) error`` — body excluded."""
    end = node.end_byte
    for ch in node.children:
        if ch.type == "block":
            end = ch.start_byte
            break
    sig = source_bytes[node.start_byte : end].decode("utf-8", errors="replace")
    return _collapse(sig).rstrip("{").strip()


def _type_signature(node: Node, source_bytes: bytes) -> str:
    """``type Num[T any] struct`` / ``type Duration = time.Duration``.

    Cuts at the first ``{`` (struct/interface body opener); composite type
    declarations without a body (``type Pair[K comparable, V any] map[K]V``)
    keep their full text.
    """
    raw = source_bytes[node.start_byte : node.end_byte]
    brace = raw.find(b"{")
    sig = raw if brace == -1 else raw[:brace]
    return _collapse(sig.decode("utf-8", errors="replace")).strip()


def _receiver_base_type(node: Node, source_bytes: bytes) -> str:
    """Base type name of a method receiver (``r *Repo`` -> ``Repo``)."""
    for ch in node.children:
        if ch.type == "parameter_list":  # first parameter_list is the receiver
            for p in ch.children:
                if p.type == "parameter_declaration":
                    t = p.child_by_field_name("type")
                    if t is None:
                        return ""
                    names = _extract_type_names(t, source_bytes, include_type_args=False)
                    return names[0] if names else ""
            return ""
    return ""


def _enclosing_callable(node: Node, source_bytes: bytes) -> str:
    """Simple name of the function enclosing ``node`` (``calls`` drill-down).

    Returns "" when the node is not inside any function.
    """
    cur = node.parent
    while cur is not None:
        if cur.type in ("function_declaration", "method_declaration"):
            ident = cur.child_by_field_name("name")
            if ident is None:
                ident = _child_by_type(cur, "identifier") or _child_by_type(cur, "field_identifier")
            if ident is not None:
                return _node_text(ident, source_bytes).strip()
        cur = cur.parent
    return ""


def _is_inside_error_call(node: Node, source_bytes: bytes) -> bool:
    """True when ``node`` sits inside a ``panic(..)`` / ``*.Errorf(..)`` call."""
    cur = node.parent
    while cur is not None:
        if cur.type in ("function_declaration", "method_declaration", "type_declaration"):
            return False
        if cur.type == "call_expression":
            callee = None
            for ch in cur.children:
                if ch.type in ("identifier", "selector_expression"):
                    callee = ch
                    break
            if callee is not None:
                text = _node_text(callee, source_bytes)
                last = text.split(".")[-1].strip()
                if last in _ERROR_CALLEES:
                    return True
        cur = cur.parent
    return False


class GoExtractor:
    """Tree-sitter extractor for ``.go`` files (packages, modules, commands)."""

    extensions: tuple[str, ...] = (".go",)
    # Vendored dependencies are third-party code, not the project's own.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"vendor"})
    # go.sum is a dependency lockfile.
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".sum"})
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"go": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(GO_LANGUAGE)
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

        def add_relation(
            source: str,
            relation: str,
            target: str,
            *,
            type_params: frozenset[str] = frozenset(),
            source_method: str = "",
            line_start: int | None = None,
        ) -> None:
            if not source or not target or target in type_params:
                return
            relations.append(
                ExtractedRelation(
                    source,
                    relation,
                    target,
                    source_method=source_method,
                    line_start=line_start,
                )
            )

        def extract_types(
            node: Node, type_params: frozenset[str], owner: str, include_type_args: bool = True
        ) -> None:
            for tname in _extract_type_names(node, source_bytes, include_type_args):
                add_relation(owner, "uses_type", tname, type_params=type_params)

        def scan_body(node: Node, owner: str, str_key: str) -> None:
            """Collect ``calls`` / ``uses_type`` / ui strings inside a body."""
            node_type = node.type

            if node_type == "call_expression":
                # `calls` relation bornée (même heuristique que Java/Rust) :
                # l'appel n'est enregistré que quand le premier segment du
                # callee est un identifiant simple en majuscule (convention Go
                # : nom de type exporté). Les appels package-qualifiés
                # (`fmt.Println`), les méthodes sur variable (`r.db.Ping()`)
                # et les fonctions libres (`helper()`) sont volontairement
                # ignorés. Pas de résolution FQN (`target_fqn` vide) : le
                # canal graphe retombe sur le nom simple.
                callee = None
                for ch in node.children:
                    if ch.type in ("identifier", "selector_expression"):
                        callee = ch
                        break
                if callee is not None and callee.type == "selector_expression":
                    first_seg = _node_text(callee, source_bytes).split(".")[0].strip()
                    if (
                        first_seg
                        and first_seg[0].isupper()
                        and first_seg.replace("_", "").isalnum()
                    ):
                        src_method = _enclosing_callable(node, source_bytes)
                        add_relation(
                            owner or src_method,
                            "calls",
                            first_seg,
                            source_method=src_method,
                            line_start=node.start_point[0] + 1,
                        )
                for child in node.children:
                    scan_body(child, owner, str_key)
                return

            if node_type == "composite_literal":
                # `Token{ .. }` literal : le type construit est un usage.
                type_child = node.children[0] if node.children else None
                if type_child is not None and type_child.type in _TYPE_NODES:
                    extract_types(type_child, frozenset(), owner or str_key)
                for child in node.children:
                    scan_body(child, owner, str_key)
                return

            if node_type in ("interpreted_string_literal", "raw_string_literal"):
                # Take the FULL literal text (the ``*_content`` child stops at
                # the first escape sequence); strip the surrounding quotes.
                raw = _node_text(node, source_bytes)
                if node_type == "interpreted_string_literal":
                    val = raw[1:-1] if raw.startswith('"') and raw.endswith('"') else raw
                else:
                    val = raw[1:-1] if raw.startswith("`") and raw.endswith("`") else raw
                line = node.start_point[0] + 1
                if len(val) >= 8 and (line, val) not in seen_strings:
                    kind = None
                    if _URL_RE.search(val):
                        kind = "route"
                    elif _is_inside_error_call(node, source_bytes) or (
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
                                key=str_key,
                                text=val[:300],
                            )
                        )
                return

            for child in node.children:
                scan_body(child, owner, str_key)

        for child in root.children:
            node_type = child.type

            if node_type == "package_clause":
                ident = _child_by_type(child, "package_identifier")
                if ident is not None:
                    package_name = _node_text(ident, source_bytes).strip()
                    skeleton_lines.append(f"package {package_name}")
                continue

            if node_type == "import_declaration":
                specs = [ch for ch in child.children if ch.type == "import_spec"]
                if not specs:
                    for lst in child.children:
                        if lst.type == "import_spec_list":
                            specs = [ch for ch in lst.children if ch.type == "import_spec"]
                            break
                for spec in specs:
                    lit = _child_by_type(spec, "interpreted_string_literal")
                    if lit is None:
                        continue
                    content = _child_by_type(lit, "interpreted_string_literal_content")
                    path = _node_text(content, source_bytes) if content is not None else ""
                    path = path.strip()
                    if path:
                        imports.append(path)
                continue

            if node_type == "type_declaration":
                # Doc comments attach to the whole `type` declaration (the
                # grammar places the comment as a sibling of the declaration,
                # not of the inner type_spec).
                decl_doc = _preceding_doc(child, source_bytes)
                for spec in child.children:
                    if spec.type not in ("type_spec", "type_alias"):
                        continue
                    name_node = spec.child_by_field_name("name")
                    name = (
                        _node_text(name_node, source_bytes).strip()
                        if name_node is not None
                        else "<anonymous>"
                    )
                    type_params = _type_parameter_names(spec, source_bytes)
                    doc = decl_doc
                    # The `type` keyword lives on the parent declaration; the
                    # spec text alone starts at the name.
                    sig = f"type {_type_signature(spec, source_bytes)}"

                    body = _child_by_type(spec, "struct_type") or _child_by_type(
                        spec, "interface_type"
                    )
                    if body is not None and body.type == "struct_type":
                        symbol_type = "go_struct"
                    elif body is not None:
                        symbol_type = "go_interface"
                    else:
                        symbol_type = "go_type"  # alias ou type défini

                    if body is not None and body.type == "struct_type":
                        skeleton_lines.append(f"{sig} {{")
                        field_list = _child_by_type(body, "field_declaration_list")
                        if field_list is not None:
                            for fld in field_list.children:
                                if fld.type != "field_declaration":
                                    continue
                                f_txt = _collapse(_node_text(fld, source_bytes))
                                skeleton_lines.append(f"  {f_txt[:160]};")
                                for fch in fld.children:
                                    if fch.type in _TYPE_NODES:
                                        extract_types(fch, type_params, name)
                        skeleton_lines.append("}")
                    elif body is not None:
                        skeleton_lines.append(f"{sig} {{")
                        for member in body.children:
                            if member.type == "method_elem":
                                m_txt = _collapse(_node_text(member, source_bytes))
                                skeleton_lines.append(f"  {m_txt[:160]}")
                                for mch in member.children:
                                    if mch.type in _TYPE_NODES:
                                        extract_types(mch, type_params, name)
                            elif member.type == "type_elem":
                                # Interface embarquée : `io.Closer` -> extends.
                                skeleton_lines.append(
                                    f"  {_collapse(_node_text(member, source_bytes))[:160]}"
                                )
                                emb = _child_by_type(member, "qualified_type") or (
                                    _child_by_type(member, "type_identifier")
                                )
                                if emb is not None:
                                    emb_names = _extract_type_names(
                                        emb, source_bytes, include_type_args=False
                                    )
                                    for tname in emb_names:
                                        add_relation(name, "extends", tname)
                        skeleton_lines.append("}")
                    else:
                        # Alias / type défini sans corps (`type ID = string`,
                        # `type MyInt int`, `type Pair[K any] map[K]V`).
                        skeleton_lines.append(f"{sig};")
                        if spec.type == "type_alias":
                            # L'alias renomme un type existant (souvent
                            # externe) : le membre droit est déjà couvert par
                            # la liste d'imports ; on l'omet pour éviter
                            # l'auto-référence `Duration --uses_type-->
                            # Duration`.
                            pass
                        else:
                            # NB : comparer par `id` et non par identité Python
                            # — les bindings recréent des wrappers à chaque
                            # accès aux enfants.
                            for ch in spec.children:
                                if ch.type not in _TYPE_NODES:
                                    continue
                                if name_node is not None and ch.id == name_node.id:
                                    continue
                                extract_types(ch, type_params, name, include_type_args=True)

                    full_text = _node_text(spec, source_bytes)
                    symbols.append(
                        ExtractedSymbol(
                            parent_name="",
                            name=name,
                            symbol_type=symbol_type,
                            signature=sig[:300],
                            doc=doc[:1500],
                            body_preview=full_text[:1500],
                            start_line=spec.start_point[0] + 1,
                            end_line=spec.end_point[0] + 1,
                            content_hash=sha256_text(f"\n{name}\n{sig}\n{doc}\n{full_text}"),
                        )
                    )
                continue

            if node_type in ("function_declaration", "method_declaration"):
                name_node = child.child_by_field_name("name")
                if name_node is None:
                    name_node = _child_by_type(child, "identifier")
                name = (
                    _node_text(name_node, source_bytes).strip()
                    if name_node is not None
                    else "<anonymous>"
                )
                is_method = node_type == "method_declaration"
                receiver_type = _receiver_base_type(child, source_bytes) if is_method else ""
                parent_name = receiver_type
                sig = _func_signature(child, source_bytes)
                doc = _preceding_doc(child, source_bytes)
                type_params = _type_parameter_names(child, source_bytes)
                full_text = _node_text(child, source_bytes)
                start_l = child.start_point[0] + 1
                end_l = child.end_point[0] + 1
                skeleton_lines.append(sig)

                # uses_type des paramètres et du type de retour (le corps est
                # couvert par `calls` et les ui strings). Pour une méthode, le
                # premier parameter_list est le receiver : son type est déjà
                # porté par `parent_name`, on l'exclut.
                param_lists = [ch for ch in child.children if ch.type == "parameter_list"]
                for i, pl in enumerate(param_lists):
                    if is_method and i == 0:
                        continue
                    extract_types(pl, type_params, parent_name or name)
                result = child.child_by_field_name("result")
                if result is not None and result.type in _TYPE_NODES:
                    extract_types(result, type_params, parent_name or name)
                for ch in child.children:
                    if ch.type in _TYPE_NODES and ch.type != "parameter_list":
                        extract_types(ch, type_params, parent_name or name)

                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type="go_function",
                        signature=sig[:300],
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
                                    signature=sig[:300],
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
                                signature=sig[:300],
                                doc="",
                                body_preview=chunk_body[:1800],
                                start_line=chunk_start,
                                end_line=end_l,
                                content_hash=sha256_text(
                                    f"{parent_name}\n{sig}\n{chunk_start}-{end_l}\n{chunk_body}"
                                ),
                            )
                        )

                body = _child_by_type(child, "block")
                if body is not None:
                    str_key = parent_name or name
                    scan_body(body, parent_name, str_key)
                continue

            # const_declaration / var_declaration : ignorés volontairement
            # (parité avec l'extracteur Rust, qui ne symbolise pas les
            # constantes de niveau module).

        class_skeleton = "\n".join(skeleton_lines)[:4200]
        # Déduplique par (source, relation, cible, méthode) en gardant la
        # première occurrence (cf. rust_extractor.py).
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="go",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
