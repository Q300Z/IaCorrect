"""Tree-sitter C++ extractor with AST relations and compact skeletons.

Reuses the official ``tree-sitter-cpp`` grammar from PyPI (same pattern as
``go_extractor.py``): no hand-rolled parser. Symbol types follow the
per-language prefix convention (``cpp_class``, ``cpp_function``, ...).

C++-specific notes:

- Extensions include ``.h``: the C++ grammar is a superset of C, so C
  headers parse fine too (there is no separate C extractor).
- In-class methods WITH a body are ``function_definition`` nodes inside the
  class ``field_declaration_list``; declaration-only methods are
  ``field_declaration`` / ``declaration`` wrapping a ``function_declarator``.
  Data members are ``field_declaration`` without a declarator.
- Out-of-class definitions (``void Widget::render()``) carry a
  ``qualified_identifier`` ``Class::member``: the first segment is the class
  simple name (``parent_name``), the last segment the member name.
  Constructor/destructor detection is textual (``~Name`` / ``Name::Name``);
  conversion operators become ``cpp_method`` named ``operator <type>``.
- Inheritance ``class B : public A`` -> ``extends`` for every base (the
  public/protected/private access specifiers are ignored).
- ``package_name`` = the dotted chain of the file's single root namespace
  (``namespace a { namespace b { ... } }`` -> ``a.b``; C++17
  ``namespace a::b {}`` likewise); empty when the file declares several
  root namespaces or none.
- ``calls`` is bounded (same heuristic as Go/Rust/Java/C#/Elixir): only
  qualified callees whose FIRST segment is an uppercase identifier
  (``Validator::Check(...)``) are recorded, with **no FQN resolution**
  (``target_fqn`` empty). Free functions, member calls on variables
  (``obj.method()``) and ``operator`` calls are intentionally ignored.
- Template parameters (``template <typename T>``) are excluded from
  ``uses_type`` targets (``T`` is not a domain type); template wrappers
  prefix the signature/skeleton with ``template <...>``.
- Forward declarations (``class Widget;``) produce no symbol; explicit
  instantiations (``template class Matrix<int, 3>;``) parse with a MISSING
  node that error recovery skips.
- Function bodies are scanned for bounded ``calls``, ``new``-construction
  usages and UI strings (route/error/literal) with the same thresholds as
  Go/C#.
"""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_cpp
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

CPP_LANGUAGE = Language(tree_sitter_cpp.language())

#: ``class``/``struct``/``union`` specifier -> symbol type.
_CLASS_KINDS = {
    "class_specifier": "cpp_class",
    "struct_specifier": "cpp_struct",
    "union_specifier": "cpp_union",
}

#: Infrastructure type names that never make interesting ``uses_type``
#: targets (mirrors the Rust/Go ``_IGNORED_TYPES`` intent). ``string``
#: comes from ``std::string`` collapsing to its last segment.
_IGNORED_TYPES = frozenset(
    {"string", "size_t", "ptrdiff_t", "nullptr_t", "wchar_t", "char8_t"}
)

#: Nodes that can bear a type name at the head of a ``new`` expression.
_NEW_TYPE_NODES = frozenset({"type_identifier", "qualified_identifier", "template_type"})

#: Declarator wrappers that may hide a ``function_declarator``.
_WRAPPED_DECLARATORS = frozenset({"reference_declarator", "pointer_declarator"})

#: Declarator wrappers that may hide a data-member ``field_identifier``.
_FIELD_WRAPPERS = frozenset({"array_declarator", "pointer_declarator", "reference_declarator"})

_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _child_by_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _strip_comment_markers(txt: str) -> str:
    """Drop ``//`` or ``/* */`` markers from a raw C++ comment."""
    s = txt.strip()
    if s.startswith("//"):
        s = s[2:]
    elif s.startswith("/*"):
        s = s[2:]
        if s.endswith("*/"):
            s = s[:-2]
    return s.strip()


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect the ``//`` / ``/* */`` comments immediately preceding ``node``.

    The grammar does not attach comments to declarations, so comments are
    found by walking ``prev_sibling``. Only adjacent comments count (a blank
    line between the comment and the declaration breaks the association),
    mirroring ``go_extractor``.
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


def _extract_type_names(node: Node, source_bytes: bytes) -> list[str]:
    """Type names used inside ``node`` (params, returns, fields, templates).

    ``qualified_identifier`` collapses to its last segment
    (``std::vector<T>`` -> ``vector`` + ``T``), mirroring the Go
    ``qualified_type`` handling. ``primitive_type`` / ``auto`` yield nothing.
    """
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
            found.append(_node_text(n, source_bytes).strip())
            return
        if n.type == "qualified_identifier":
            # Last non-``::`` segment: ``std::vector<T>`` -> ``vector<T>``.
            last: Node | None = None
            for ch in n.children:
                if ch.type != "::":
                    last = ch
            if last is not None:
                visit(last)
            return
        for ch in n.children:
            visit(ch)

    visit(node)
    return [t for t in found if t and t not in _IGNORED_TYPES]


def _template_param_names(params: Node, source_bytes: bytes) -> set[str]:
    """Names declared in a ``template_parameter_list`` (``typename T, int N``)."""
    names: set[str] = set()
    for ch in params.children:
        if ch.type not in ("type_parameter_declaration", "parameter_declaration"):
            continue
        ident: Node | None = None
        for sub in ch.children:
            # ``typename T`` names T as a type_identifier, ``int N`` as an
            # identifier; last one wins (``Addable T`` -> ``T``).
            if sub.type in ("identifier", "type_identifier"):
                ident = sub
        if ident is None:
            ident = ch.child_by_field_name("name")
        if ident is not None:
            names.add(_node_text(ident, source_bytes).strip())
    return names


def _find_function_declarator(node: Node) -> Node | None:
    """``function_declarator`` of a declaration/definition, if any.

    Declaration-only members may hide it one level deeper
    (``Holder& operator=(...)`` -> ``reference_declarator``).
    """
    for ch in node.children:
        if ch.type == "function_declarator":
            return ch
        if ch.type in _WRAPPED_DECLARATORS:
            inner = _find_function_declarator(ch)
            if inner is not None:
                return inner
    return None


def _find_field_identifier(node: Node) -> Node | None:
    """``field_identifier`` of a data-member declaration, if any.

    ``T data[10];`` hides it inside an ``array_declarator`` and ``int* ptr;``
    inside a ``pointer_declarator``; function pointers resolve to ``None``
    (skipped on purpose).
    """
    for ch in node.children:
        if ch.type == "field_identifier":
            return ch
        if ch.type in _FIELD_WRAPPERS:
            found = _find_field_identifier(ch)
            if found is not None:
                return found
    return None


def _find_operator_cast(node: Node) -> Node | None:
    """Conversion operator of a declaration/definition (``operator bool()``).

    Sits directly under a declaration (in-class) or inside a
    ``qualified_identifier`` (out-of-class ``Vec::operator bool()``).
    """
    for ch in node.children:
        if ch.type == "operator_cast":
            return ch
    qi = _child_by_type(node, "qualified_identifier")
    if qi is not None:
        for ch in qi.children:
            if ch.type == "operator_cast":
                return ch
    return None


def _name_from_tail(node: Node, source_bytes: bytes) -> tuple[str, bool]:
    """``(member name, is_destructor)`` from a declarator tail node.

    Accepts a ``function_declarator`` (its ``identifier`` /
    ``field_identifier`` / ``destructor_name`` / ``operator_name`` child) or
    a qualified-identifier segment.
    """
    if node.type == "destructor_name":
        return _node_text(node, source_bytes).strip(), True
    if node.type in ("identifier", "field_identifier", "operator_name"):
        # Qualified-identifier segments are leaf nodes (``Token::validate``).
        txt = _node_text(node, source_bytes).strip()
        return txt, txt.startswith("~")
    for ch in node.children:
        if ch.type in ("identifier", "field_identifier", "destructor_name", "operator_name"):
            txt = _node_text(ch, source_bytes).strip()
            return txt, txt.startswith("~")
    return "", False


def _operator_cast_name(cast: Node, source_bytes: bytes) -> str:
    """``operator bool`` / ``operator std::string`` style member name."""
    for ch in cast.children:
        if ch.type == "placeholder_type_specifier":
            continue  # degenerate ``operator auto()``
        if ch.type in ("primitive_type", "type_identifier", "qualified_identifier", "template_type"):
            name = _node_text(ch, source_bytes).strip()
            if ch.type == "qualified_identifier":
                name = name.split("::")[-1].strip()
            return f"operator {name}"
    return "operator"


def _flatten_qualified(qi: Node) -> list[Node]:
    """Flat segment list of a (possibly nested) ``qualified_identifier``.

    tree-sitter-cpp nests multi-segment names (``acme::Token::helper`` ->
    ``acme :: (Token :: helper)``); flattening lets owner resolution and
    name extraction see every segment.
    """
    out: list[Node] = []
    for ch in qi.children:
        if ch.type == "::":
            continue
        if ch.type == "qualified_identifier":
            out.extend(_flatten_qualified(ch))
        else:
            out.append(ch)
    return out


def _recovered_operator_name(parts: list[Node], source_bytes: bytes) -> str:
    """Recover ``operator X`` from a flattened qualified identifier.

    tree-sitter-cpp cannot parse a flat ``Class::operator X`` when a return
    type precedes it (``bool Vec::operator bool()``): the ``operator``
    keyword becomes an ERROR node (grammar gap, still present in 0.23.x).
    Returns "" when the ERROR is not an operator keyword or no type follows
    it, so the caller skips the symbol.
    """
    for i, ch in enumerate(parts):
        if ch.type != "ERROR":
            continue
        if not _node_text(ch, source_bytes).strip().startswith("operator"):
            return ""
        for nxt in parts[i + 1 :]:
            if nxt.type == "::":
                continue
            if nxt.type in (
                "primitive_type",
                "type_identifier",
                "qualified_identifier",
                "template_type",
                "identifier",
            ):
                name = _node_text(nxt, source_bytes).strip()
                if nxt.type == "qualified_identifier":
                    name = name.split("::")[-1].strip()
                return f"operator {name}"
            return ""
        return ""
    return ""


def _namespace_name(node: Node, source_bytes: bytes) -> str:
    """Name of a ``namespace_definition`` (``A`` / ``A::B`` / "" if anonymous)."""
    end = node.end_byte
    for ch in node.children:
        if ch.type == "declaration_list":
            end = ch.start_byte
            break
    raw = source_bytes[node.start_byte:end].decode("utf-8", errors="replace")
    raw = raw.lstrip()
    if raw.startswith("namespace"):
        raw = raw[len("namespace") :]
    return _collapse(raw).rstrip("{").strip()


def _namespace_segments(name: str) -> list[str]:
    """Segments of a namespace name, ``::``-aware (C++17 ``A::B`` style)."""
    return [seg.strip() for seg in name.split("::") if seg.strip()]


def _namespace_chain(ns_node: Node, source_bytes: bytes) -> str:
    """Dotted chain of a root namespace, following its first nested namespace."""
    name = _namespace_name(ns_node, source_bytes)
    if not name:
        return ""
    # C++17 ``namespace acme::auth {}`` keeps both segments; the nested
    # old-style form contributes one segment per ``namespace_definition``.
    chain = _namespace_segments(name)
    body = _child_by_type(ns_node, "declaration_list")
    if body is not None:
        for ch in body.children:
            if ch.type == "namespace_definition":
                inner = _namespace_chain(ch, source_bytes)
                if inner:
                    chain.append(inner)
                    break
    return ".".join(chain)


def _root_package_name(root: Node, source_bytes: bytes) -> str:
    """Dotted chain of the file's single root namespace, else ""."""
    roots = [c for c in root.children if c.type == "namespace_definition"]
    if len(roots) != 1:
        return ""
    return _namespace_chain(roots[0], source_bytes)


def _enclosing_callable(node: Node, source_bytes: bytes) -> str:
    """Simple name of the function enclosing ``node`` (``calls`` drill-down).

    Returns "" when the node is not inside any function.
    """
    cur = node.parent
    while cur is not None:
        if cur.type == "function_definition":
            decl = _find_function_declarator(cur)
            if decl is not None:
                qi = _child_by_type(decl, "qualified_identifier")
                if qi is not None:
                    parts = _flatten_qualified(qi)
                    if parts:
                        name, _ = _name_from_tail(parts[-1], source_bytes)
                        return name
                name, _ = _name_from_tail(decl, source_bytes)
                return name
            cast = _find_operator_cast(cur)
            if cast is not None:
                return _operator_cast_name(cast, source_bytes)
        elif cur.type in ("field_declaration", "declaration"):
            decl = _find_function_declarator(cur)
            if decl is not None:
                name, _ = _name_from_tail(decl, source_bytes)
                if name:
                    return name
        cur = cur.parent
    return ""


def _is_inside_throw(node: Node) -> bool:
    """True when ``node`` sits inside a ``throw`` statement (error UI string)."""
    cur = node.parent
    while cur is not None:
        if cur.type == "throw_statement":
            return True
        cur = cur.parent
    return False


class CppExtractor:
    """Tree-sitter extractor for C++ sources and headers."""

    #: ``.h`` and ``.c`` are included on purpose: the C++ grammar parses C
    #: headers and C sources too (plain C is a subset of what it handles).
    extensions: tuple[str, ...] = (".c", ".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h++", ".h")
    # Common CMake/IDE build directories (``build`` is not in BASE_EXCLUDED_DIRS).
    EXCLUDED_DIRS: frozenset[str] = frozenset(
        {"build", "out", "cmake-build-debug", "cmake-build-release"}
    )
    #: Qt moc output is generated, never hand-written.
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".moc"})
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"cpp": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(CPP_LANGUAGE)
        source_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        root = tree.root_node

        package_name = _root_package_name(root, source_bytes)
        imports: list[str] = []
        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        seen_strings: set[tuple[int, str]] = set()
        skeleton_lines: list[str] = []
        #: Simple names of the enclosing namespaces (dotted ``ns_name()``).
        namespace_stack: list[str] = []
        #: Simple names of the enclosing classes.
        type_stack: list[str] = []
        #: Parallel stack of the enclosing types' template parameter names, so
        #: members of ``Matrix<T>`` never leak ``T`` into uses_type.
        tp_stack: list[frozenset[str]] = []
        #: Simple names of the types defined in this file (classes/structs/
        #: unions, forward declarations included). Used to tell a qualified
        #: out-of-class definition of a method (``Class::method``) from one
        #: of a namespace free function (``ns::helper``).
        known_types: set[str] = set()

        def active_type_params() -> frozenset[str]:
            acc: set[str] = set()
            for tp in tp_stack:
                acc |= tp
            return frozenset(acc)

        def ns_name() -> str:
            return ".".join(namespace_stack)

        def owner_name() -> str:
            return type_stack[-1] if type_stack else ""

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

        def extract_types(node: Node, owner: str, type_params: frozenset[str]) -> None:
            for tname in _extract_type_names(node, source_bytes):
                add_relation(owner, "uses_type", tname, type_params=type_params)

        def maybe_ui_string(node: Node, val: str) -> None:
            line = node.start_point[0] + 1
            if len(val) >= 8 and (line, val) not in seen_strings:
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
                            key=owner_name() or _enclosing_callable(node, source_bytes),
                            text=val[:300],
                        )
                    )

        def scan_body(node: Node) -> None:
            """Collect bounded ``calls`` / construction usages / UI strings."""
            node_type = node.type

            if node_type == "call_expression":
                # `calls` relation bornée (même heuristique que Go/C#/Java) :
                # enregistrée seulement quand le premier segment du callee est
                # un identifiant simple en majuscule (`Validator::Check(t)`).
                # Les appels package-qualifiés (`std::sort`), les méthodes sur
                # variable (`obj.method()`) et les fonctions libres sont
                # volontairement ignorés. Pas de résolution FQN.
                callee = node.children[0] if node.children else None
                if callee is not None and callee.type == "qualified_identifier":
                    first = ""
                    for ch in callee.children:
                        if ch.type == "::":
                            break
                        if ch.type in ("namespace_identifier", "identifier"):
                            first = _node_text(ch, source_bytes).strip()
                            break
                    if first and first[0].isupper() and first.replace("_", "").isalnum():
                        src_method = _enclosing_callable(node, source_bytes)
                        add_relation(
                            owner_name() or src_method,
                            "calls",
                            first,
                            source_method=src_method,
                            line_start=node.start_point[0] + 1,
                        )
                for child in node.children:
                    scan_body(child)
                return

            if node_type == "new_expression":
                # `new Holder(3)` : le type construit est un usage (même
                # repli que ``calls`` : classe, sinon la fonction englobante).
                new_owner = owner_name() or _enclosing_callable(node, source_bytes)
                for ch in node.children:
                    if ch.type in _NEW_TYPE_NODES:
                        extract_types(ch, new_owner, frozenset())
                        break
                for child in node.children:
                    scan_body(child)
                return

            if node_type == "string_literal":
                raw = _node_text(node, source_bytes)
                val = raw[1:-1] if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"' else raw
                maybe_ui_string(node, val)
                return

            for child in node.children:
                scan_body(child)

        def record_include(member: Node) -> None:
            """``#include <vector>`` / ``#include "foo.h"`` feed ``imports``."""
            raw = _node_text(member, source_bytes)
            raw = raw.replace("#include", "", 1).strip()
            angle = raw.startswith("<") and raw.endswith(">")
            quoted = len(raw) >= 2 and raw[0] in ('"', "'") and raw[-1] == raw[0]
            if angle or quoted:
                imports.append(raw[1:-1])

        def process_function(
            node: Node,
            indent: str,
            *,
            template_prefix: str = "",
            tp_names: frozenset[str] = frozenset(),
            doc_node: Node | None = None,
        ) -> None:
            """Free function, method (in/out of class), ctor/dtor symbol."""
            decl = _find_function_declarator(node)
            qi: Node | None = None
            if decl is not None:
                qi = _child_by_type(decl, "qualified_identifier")
            else:
                # Out-of-class conversion operator: the qualified identifier
                # sits directly under ``function_definition``.
                qi = _child_by_type(node, "qualified_identifier")
            cast = _find_operator_cast(node)

            member_name = ""
            is_dtor = False
            qualified_first = ""
            qualified_owner = ""
            free_ns = ""
            if qi is not None:
                parts = _flatten_qualified(qi)
                if parts:
                    qualified_first = _node_text(parts[0], source_bytes).strip()
                    if any(c.type == "ERROR" for c in parts):
                        # Grammar gap: a leading return type before a flat
                        # ``Class::operator X`` leaves an ERROR node where
                        # ``operator_cast`` should sit; recover or skip.
                        member_name = _recovered_operator_name(parts, source_bytes)
                    else:
                        tail = parts[-1]
                        if tail.type == "operator_cast":
                            # Well-formed nested out-of-class conversion
                            # operator (``ns::Class::operator bool()``): the
                            # cast sits inside the qualified identifier and
                            # ``_find_operator_cast`` cannot see it.
                            cast = tail
                        else:
                            member_name, is_dtor = _name_from_tail(tail, source_bytes)
                    # Owner segment: the last one before the member name
                    # that names a known type or follows the uppercase class
                    # convention (``Class::method``, ``ns::Class::method``).
                    # Otherwise it is a namespace free function
                    # (``ns::helper``): the leading lowercase segments form
                    # the dotted namespace chain (``a::b::helper`` -> ``a.b``).
                    ns_chain: list[str] = []
                    for seg in parts[:-1]:
                        if seg.type not in ("namespace_identifier", "identifier"):
                            continue
                        txt = _node_text(seg, source_bytes).strip()
                        if not txt:
                            continue
                        if txt in known_types or txt[0].isupper():
                            qualified_owner = txt
                            ns_chain = []  # the class owner breaks the chain
                        else:
                            ns_chain.append(txt)
                    free_ns = ".".join(ns_chain)
            if not member_name:
                if cast is not None:
                    member_name = _operator_cast_name(cast, source_bytes)
                elif decl is not None:
                    member_name, is_dtor = _name_from_tail(decl, source_bytes)
            if not member_name:
                return

            if qualified_owner:
                parent = qualified_owner
                if is_dtor or member_name.startswith("~"):
                    sym_type = "cpp_destructor"
                elif member_name == qualified_owner:
                    sym_type = "cpp_constructor"
                else:
                    sym_type = "cpp_method"
            elif qualified_first:
                # ``ns::helper``: free function defined outside its
                # namespace; the owning namespace is the last segment
                # before the member name.
                parent = free_ns or ns_name()
                sym_type = "cpp_function"
            elif type_stack:
                parent = type_stack[-1]
                if is_dtor or member_name.startswith("~"):
                    sym_type = "cpp_destructor"
                elif member_name == parent:
                    sym_type = "cpp_constructor"
                else:
                    sym_type = "cpp_method"
            else:
                parent = ns_name()
                sym_type = "cpp_function"

            body: Node | None = None
            if node.type == "function_definition":
                end = node.end_byte
                for ch in node.children:
                    if ch.type == "compound_statement":
                        end = ch.start_byte
                        body = ch
                        break
                sig = _collapse(
                    source_bytes[node.start_byte : end].decode("utf-8", errors="replace")
                )
            else:
                sig = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
            full_sig = f"{template_prefix}{sig}".strip() if template_prefix else sig
            doc = _preceding_doc(doc_node or node, source_bytes)
            full_text = _node_text(node, source_bytes)
            start_l = node.start_point[0] + 1
            end_l = node.end_point[0] + 1
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=member_name,
                    symbol_type=sym_type,
                    signature=full_sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(f"{parent}\n{full_sig}\n{doc}\n{full_text}"),
                )
            )
            skeleton_lines.append(f"{indent}{full_sig[:160]}")

            if len(full_text) > 2200 and body is not None:
                fn_lines = full_text.splitlines()
                chunk_buf: list[str] = []
                chunk_start = start_l
                char_acc = 0

                def emit_chunk(chunk_body: str, chunk_start_line: int, chunk_end_line: int) -> None:
                    symbols.append(
                        ExtractedSymbol(
                            parent_name=parent,
                            name=member_name,
                            symbol_type="method_chunk",
                            signature=full_sig[:300],
                            doc="",
                            body_preview=chunk_body[:1800],
                            start_line=chunk_start_line,
                            end_line=chunk_end_line,
                            content_hash=sha256_text(
                                f"{parent}\n{full_sig}\n{chunk_start_line}-{chunk_end_line}\n{chunk_body}"
                            ),
                        )
                    )

                for offset, fline in enumerate(fn_lines):
                    cur_l = start_l + offset
                    if offset < 35 and char_acc == 0:
                        chunk_start = cur_l + 1
                        continue
                    chunk_buf.append(fline)
                    char_acc += len(fline) + 1
                    if char_acc >= 1600:
                        emit_chunk("\n".join(chunk_buf), chunk_start, cur_l)
                        chunk_buf = []
                        chunk_start = cur_l + 1
                        char_acc = 0
                if chunk_buf and char_acc >= 120:
                    emit_chunk("\n".join(chunk_buf), chunk_start, end_l)

            # Out-of-class definitions (``Class::method``, including
            # ``ns::Class::method``) attribute body relations and UI strings
            # to the class, matching in-class definitions where the owner is
            # already on the stack.
            pushed_owner = False
            if qualified_owner and not type_stack:
                type_stack.append(qualified_owner)
                pushed_owner = True

            if body is not None:
                scan_body(body)

            # Parameter/return types -> uses_type (source: class, or the
            # function name for free functions). Template params excluded.
            type_params = active_type_params() | tp_names
            uses_owner = owner_name() or member_name
            if decl is not None:
                pl = _child_by_type(decl, "parameter_list")
                if pl is not None:
                    for ch in pl.children:
                        if ch.type == "parameter_declaration":
                            extract_types(ch, uses_owner, type_params)
                trt = _child_by_type(decl, "trailing_return_type")
                if trt is not None:
                    extract_types(trt, uses_owner, type_params)
            for ch in node.children:
                if ch.type in ("function_declarator", "compound_statement") or ch.type in _WRAPPED_DECLARATORS:
                    continue
                extract_types(ch, uses_owner, type_params)
            if pushed_owner:
                type_stack.pop()

        def process_field(node: Node, indent: str) -> None:
            """Data member of a class/struct/union."""
            name_node = _find_field_identifier(node)
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
            doc = _preceding_doc(node, source_bytes)
            full_text = _node_text(node, source_bytes)
            symbols.append(
                ExtractedSymbol(
                    parent_name=owner_name(),
                    name=name,
                    symbol_type="cpp_field",
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{owner_name()}\n{sig}\n{doc}\n{full_text}"),
                )
            )
            skeleton_lines.append(f"{indent}{sig[:160]}")
            extract_types(node, owner_name(), active_type_params())

        def process_enum(node: Node, indent: str, *, doc_node: Node | None = None) -> None:
            name_node = _child_by_type(node, "type_identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            raw = _node_text(node, source_bytes)
            brace = raw.find("{")
            sig = _collapse(raw if brace == -1 else raw[:brace])
            doc = _preceding_doc(doc_node or node, source_bytes)
            member_names: list[str] = []
            elist = _child_by_type(node, "enumerator_list")
            if elist is not None:
                for ch in elist.children:
                    if ch.type != "enumerator":
                        continue
                    for sub in ch.children:
                        if sub.type in ("identifier", "qualified_identifier"):
                            member_names.append(_node_text(sub, source_bytes).strip())
                            break
            symbols.append(
                ExtractedSymbol(
                    parent_name=owner_name() or ns_name(),
                    name=name,
                    symbol_type="cpp_enum",
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=raw[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{sig}\n{doc}\n{raw}"),
                )
            )
            if member_names:
                skeleton_lines.append(
                    f"{indent}{sig[:160]} {{ {', '.join(member_names[:24])} }}"
                )
            else:
                skeleton_lines.append(f"{indent}{sig[:160]} {{")

        def process_alias(node: Node, indent: str, *, doc_node: Node | None = None) -> None:
            """``using X = T;`` / ``typedef T X;`` -> cpp_alias symbol."""
            name = ""
            target_from: Node | None = None
            if node.type == "alias_declaration":
                for ch in node.children:
                    if ch.type == "type_identifier":
                        name = _node_text(ch, source_bytes).strip()
                        break
                    if ch.type == "=":
                        target_from = ch
                        break
            else:  # type_definition: ``typedef T X;`` -> last type name
                tis = [c for c in node.children if c.type == "type_identifier"]
                if tis:
                    name = _node_text(tis[-1], source_bytes).strip()
            if not name:
                return
            sig = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
            doc = _preceding_doc(doc_node or node, source_bytes)
            full_text = _node_text(node, source_bytes)
            parent = owner_name() or ns_name()
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=name,
                    symbol_type="cpp_alias",
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{parent}\n{sig}\n{doc}\n{full_text}"),
                )
            )
            skeleton_lines.append(f"{indent}{sig[:160]}")
            if node.type == "alias_declaration" and target_from is not None:
                seen_eq = False
                for ch in node.children:
                    if ch is target_from:
                        seen_eq = True
                        continue
                    if seen_eq:
                        extract_types(ch, name, frozenset())

        def process_concept(
            node: Node, indent: str, *, template_prefix: str = "", doc_node: Node | None = None
        ) -> None:
            name_node = _child_by_type(node, "identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _collapse(_node_text(node, source_bytes)).rstrip(";").strip()
            full_sig = f"{template_prefix}{sig}".strip() if template_prefix else sig
            doc = _preceding_doc(doc_node or node, source_bytes)
            full_text = _node_text(node, source_bytes)
            symbols.append(
                ExtractedSymbol(
                    parent_name=ns_name(),
                    name=name,
                    symbol_type="cpp_concept",
                    signature=full_sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{ns_name()}\n{full_sig}\n{doc}\n{full_text}"),
                )
            )
            skeleton_lines.append(f"{indent}{full_sig[:160]}")

        def process_type_specifier(
            node: Node,
            indent: str,
            *,
            template_prefix: str = "",
            tp_names: frozenset[str] = frozenset(),
            doc_node: Node | None = None,
        ) -> None:
            """class/struct/union specifier -> cpp_class/cpp_struct/cpp_union."""
            name_node = _child_by_type(node, "type_identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            # Registered even for forward declarations so a later
            # ``Widget::helper()`` definition resolves to the right owner.
            known_types.add(name)
            body = _child_by_type(node, "field_declaration_list")
            if body is None:
                return  # Forward declaration (`class Widget;`): no symbol.
            kind = _CLASS_KINDS[node.type]
            raw = _node_text(node, source_bytes)
            brace = raw.find("{")
            sig = _collapse(raw if brace == -1 else raw[:brace])
            full_sig = f"{template_prefix}{sig}".strip() if template_prefix else sig
            doc = _preceding_doc(doc_node or node, source_bytes)
            full_text = _node_text(node, source_bytes)
            parent = ns_name()
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=name,
                    symbol_type=kind,
                    signature=full_sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{parent}\n{full_sig}\n{doc}\n{full_text}"),
                )
            )
            # Base classes -> extends (access specifiers public/protected/
            # private ignored; virtual bases are ordinary bases here).
            base = _child_by_type(node, "base_class_clause")
            if base is not None:
                for tname in _extract_type_names(base, source_bytes):
                    add_relation(name, "extends", tname, type_params=tp_names)
            skeleton_lines.append(f"{indent}{full_sig[:160]} {{")
            type_stack.append(name)
            tp_stack.append(tp_names)
            process_root(body, indent + "  ")
            tp_stack.pop()
            type_stack.pop()
            skeleton_lines.append(f"{indent}}};")

        def process_namespace(node: Node, indent: str) -> None:
            name = _namespace_name(node, source_bytes)
            segs = _namespace_segments(name)
            simple = segs[-1] if segs else ""
            doc = _preceding_doc(node, source_bytes)
            full_text = _node_text(node, source_bytes)
            sig = f"namespace {name}".strip() if name else "namespace"
            if simple:
                symbols.append(
                    ExtractedSymbol(
                        parent_name=ns_name(),
                        name=simple,
                        symbol_type="cpp_namespace",
                        signature=sig[:300],
                        doc=doc[:1500],
                        body_preview=full_text[:2000],
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        content_hash=sha256_text(f"{ns_name()}\n{sig}\n{doc}\n{full_text}"),
                    )
                )
                skeleton_lines.append(f"{indent}{sig} {{")
            body = _child_by_type(node, "declaration_list")
            if body is None:
                return
            if simple:
                # C++17 ``namespace acme::auth`` pushes every segment so the
                # dotted ``ns_name()`` chain stays correct for children.
                namespace_stack.extend(segs)
            process_root(body, indent + ("  " if simple else ""))
            if simple:
                del namespace_stack[len(segs) :]
                skeleton_lines.append(f"{indent}}}")

        def process_template(node: Node, indent: str) -> None:
            """``template <...>`` wrapper: prefix + member dispatch."""
            tpl = _child_by_type(node, "template_parameter_list")
            prefix = ""
            tp_names: frozenset[str] = frozenset()
            if tpl is not None:
                prefix = f"template {_collapse(_node_text(tpl, source_bytes))} "
                tp_names = frozenset(_template_param_names(tpl, source_bytes))
            inner: Node | None = None
            for ch in node.children:
                if ch.type not in ("template", "template_parameter_list", ";", "comment"):
                    inner = ch
                    break
            if inner is None:
                # Explicit instantiation with a missing body
                # (`template class Matrix<int, 3>;`) — error recovery skips.
                return
            it = inner.type
            if it in _CLASS_KINDS:
                process_type_specifier(
                    inner, indent, template_prefix=prefix, tp_names=tp_names, doc_node=node
                )
            elif it == "function_definition" or it == "declaration":
                process_function(
                    inner, indent, template_prefix=prefix, tp_names=tp_names, doc_node=node
                )
            elif it == "concept_definition":
                process_concept(inner, indent, template_prefix=prefix, doc_node=node)
            elif it == "enum_specifier":
                process_enum(inner, indent, doc_node=node)
            elif it in ("type_definition", "alias_declaration"):
                process_alias(inner, indent, doc_node=node)
            # MISSING / ERROR inner nodes: skipped by design.

        def process_decl(member: Node, indent: str) -> None:
            t = member.type
            if t in _CLASS_KINDS:
                process_type_specifier(member, indent)
                return
            if t == "enum_specifier":
                process_enum(member, indent)
                return
            if t == "function_definition":
                process_function(member, indent)
                return
            if t == "declaration":
                if (
                    _find_function_declarator(member) is not None
                    or _find_operator_cast(member) is not None
                ):
                    process_function(member, indent)
                    return
                inner = _child_by_type(member, "type_definition")
                if inner is not None:
                    process_alias(inner, indent)
                return
            if t == "field_declaration":
                enum_child = _child_by_type(member, "enum_specifier")
                if enum_child is not None:
                    process_enum(enum_child, indent)
                    return
                if _find_function_declarator(member) is not None:
                    process_function(member, indent)
                    return
                process_field(member, indent)
                return
            if t == "template_declaration":
                process_template(member, indent)
                return
            if t in ("type_definition", "alias_declaration"):
                process_alias(member, indent)
                return
            if t == "concept_definition":
                process_concept(member, indent)
                return
            # access_specifier, friend_declaration, static_assert_declaration,
            # comments and ERROR/MISSING nodes are intentionally skipped.

        def process_root(container: Node, indent: str) -> None:
            for member in container.children:
                t = member.type
                if t == "preproc_include":
                    record_include(member)
                    continue
                if t == "namespace_definition":
                    process_namespace(member, indent)
                    continue
                if t == "linkage_specification":
                    # extern "C" { ... }: recurse into the wrapped block.
                    for ch in member.children:
                        if ch.type == "declaration_list":
                            process_root(ch, indent)
                    continue
                process_decl(member, indent)

        process_root(root, "")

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
            language="cpp",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )