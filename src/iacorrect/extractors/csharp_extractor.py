"""Tree-sitter C# extractor with AST type relations and compact skeletons.

Reuses the official ``tree-sitter-c-sharp`` grammar from PyPI (same pattern
as ``go_extractor.py``): no hand-rolled parser. Symbol types follow the
per-language prefix convention (``cs_class``, ``cs_method``, ...).

C#-specific notes:

- ``base_list`` mixes base classes and interfaces without a syntactic
  distinction, so the relation is heuristic: entries named ``I`` + uppercase
  (Microsoft's interface naming convention) emit ``implements``, everything
  else emits ``extends``. Interface base lists always emit ``extends``
  (interface inheritance), like Java. Base-list entries also count as
  ``uses_type`` of the declared type (Java parity).
- Methods and constructors live inside a type declaration: ``parent_name``
  is the dotted path of the enclosing types (``Outer.Nested`` for nested
  classes), matching the Java extractor.
- Doc comments are ``documentation_comment`` (``///``) or ``comment``
  siblings; only immediately-preceding, adjacent comments are captured
  (a blank line breaks the doc association). ``documentation_comment``
  nodes include their trailing newline, ``comment`` ones do not, so the
  adjacency test normalises both to the comment's last content line.
- Generic type parameters (``<T>``) and constraint keywords (``class``,
  ``struct``, ...) never leak into ``uses_type`` targets. Constraint types
  (``where T : IComparable``) do, on the declaring type/method's owner.
- ``calls`` is bounded (first segment of a ``Type.Method()`` callee must be
  a simple uppercase identifier) with **no FQN resolution** (``target_fqn``
  empty), like Go/Rust/Java.
- Method bodies are scanned for bounded ``calls``, ``new Type(...)`` object
  creations (``uses_type``) and UI strings (route/error/literal). Local
  functions, operators, events and indexers are not extracted as symbols.
"""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_c_sharp
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

CS_LANGUAGE = Language(tree_sitter_c_sharp.language())

_TYPE_DECLARATIONS = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "struct_declaration",
        "record_declaration",
        "enum_declaration",
    }
)

#: Container/type nodes whose children are traversed when looking for type
#: names. Plain ``identifier`` is accepted as a type name only in contexts
#: where the caller passes ``allow_identifier=True`` (parameter types,
#: variable declarations, base lists, ...) — elsewhere identifiers are
#: variable names.
_NAME_NODES = frozenset(
    {
        "array_type",
        "nullable_type",
        "pointer_type",
        "tuple_type",
        "function_pointer_type",
        "generic_name",
        "qualified_name",
    }
)

_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)

#: C# primitives and type-parameter constraint keywords — noise for
#: ``uses_type`` relations (mirrors the Rust/Go ``_IGNORED_TYPES`` intent).
_IGNORED_TYPES = frozenset(
    {
        "bool",
        "byte",
        "sbyte",
        "char",
        "decimal",
        "double",
        "float",
        "int",
        "uint",
        "long",
        "ulong",
        "short",
        "ushort",
        "object",
        "string",
        "void",
        "nint",
        "nuint",
        "dynamic",
        "var",
        # constraint keywords (`where T : class`, ...): never domain types.
        "class",
        "struct",
        "notnull",
        "unmanaged",
        "default",
    }
)

#: Interface naming convention (Microsoft guidelines): ``I`` + uppercase.
#: Used to split ``base_list`` into ``implements`` vs ``extends``.
def _is_interface_name(name: str) -> bool:
    return len(name) > 1 and name[0] == "I" and name[1].isupper()


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _child_by_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _strip_comment_markers(txt: str) -> str:
    """Drop ``///``, ``//`` or ``/* */`` markers from a raw comment."""
    s = txt.strip()
    if s.startswith("///"):
        s = s[3:]
    elif s.startswith("//"):
        s = s[2:]
    elif s.startswith("/*"):
        s = s[2:]
        if s.endswith("*/"):
            s = s[:-2]
    return s.strip()


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect the ``///`` / ``//`` comments immediately preceding ``node``.

    Only adjacent comments count (a blank line between the comment and the
    declaration breaks the doc association), mirroring ``go_extractor``.
    ``documentation_comment`` nodes span their trailing newline, plain
    ``comment`` nodes do not: both are normalised to the comment's last
    content line before the adjacency test.
    """
    docs: list[str] = []
    cur = node.prev_sibling
    expected_start = node.start_point[0]  # 0-based line of the declaration
    while cur is not None and cur.type in ("comment", "documentation_comment"):
        ends_with_newline = _node_text(cur, source_bytes).endswith("\n")
        last_content_line = cur.end_point[0] - (1 if ends_with_newline else 0)
        if last_content_line != expected_start - 1:
            break
        txt = _strip_comment_markers(_node_text(cur, source_bytes))
        if txt:
            docs.append(txt)
        expected_start = cur.start_point[0]
    docs.reverse()
    return "\n".join(docs).strip()


def _extract_type_names(
    node: Node, source_bytes: bytes, allow_identifier: bool = True
) -> list[str]:
    """Extract clean type names from a type-position node.

    ``qualified_name`` collapses to its last segment (``System.Text.StringBuilder``
    -> ``StringBuilder``), mirroring the Go/Rust handling. ``generic_name``
    keeps its type arguments (``List<int>`` -> ``List``).
    """
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier" or (n.type == "identifier" and allow_identifier):
            name = _node_text(n, source_bytes).strip()
            if name:
                found.append(name)
            return
        if n.type == "predefined_type":
            found.append(_node_text(n, source_bytes).strip())
            return
        if n.type == "qualified_name":
            last = _node_text(n, source_bytes).split(".")[-1].strip()
            if last:
                found.append(last)
            return
        if n.type in _NAME_NODES:
            for ch in n.children:
                visit(ch)
            return
        # Unknown container: keep descending (parameter_list, variable_declaration, ...).
        for ch in n.children:
            visit(ch)

    visit(node)
    return [t for t in found if t not in _IGNORED_TYPES]


def _type_parameter_names(node: Node, source_bytes: bytes) -> frozenset[str]:
    """Names declared in a ``<T, ...>`` type_parameter_list (if any)."""
    params = node.child_by_field_name("type_parameters") or _child_by_type(
        node, "type_parameter_list"
    )
    names: set[str] = set()
    if params is None:
        return frozenset()
    for ch in params.children:
        if ch.type == "type_parameter":
            ident = ch.child_by_field_name("name") or _child_by_type(ch, "identifier")
            if ident is not None:
                names.add(_node_text(ident, source_bytes).strip())
    return frozenset(names)


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _type_signature(node: Node, source_bytes: bytes) -> str:
    """``public sealed class Token : IClaims, IDisposable`` / record/enum forms.

    Cuts at the member body opener (``declaration_list`` /
    ``enum_member_declaration_list``) or at the first ``;`` (records,
    delegates); declarations without a body keep their full text.
    """
    raw = source_bytes[node.start_byte : node.end_byte]
    cut = len(raw)
    for ch in node.children:
        if ch.type in ("declaration_list", "enum_member_declaration_list"):
            cut = min(cut, ch.start_byte - node.start_byte)
    semi = raw.find(b";")
    if semi != -1:
        cut = min(cut, semi)
    sig = raw[:cut].decode("utf-8", errors="replace")
    return _collapse(sig).strip()


def _method_signature(node: Node, source_bytes: bytes) -> str:
    """``public bool Verify(IClocks clock)`` — body excluded, ``where`` kept."""
    end = node.end_byte
    for ch in node.children:
        if ch.type in ("block", "arrow_expression_clause"):
            end = ch.start_byte
            break
    sig = source_bytes[node.start_byte : end].decode("utf-8", errors="replace")
    sig = sig.rstrip(";").rstrip()
    return _collapse(sig)


def _base_entries(node: Node, source_bytes: bytes) -> list[str]:
    """Clean base type names of a ``base_list`` (``:`` / ``,`` skipped)."""
    bl = _child_by_type(node, "base_list")
    if bl is None:
        return []
    names: list[str] = []
    for ch in bl.children:
        if ch.type in ("identifier", "qualified_name", "generic_name"):
            found = _extract_type_names(ch, source_bytes, allow_identifier=True)
            if found:
                names.append(found[0])
    return names


def _first_segment(node: Node | None, source_bytes: bytes) -> str:
    """Leftmost simple segment of a callee expression.

    ``Validator`` -> ``Validator`` ; ``Helper<int>`` -> ``Helper`` ;
    ``Console.Error`` -> ``Console`` (leftmost identifier wins).
    """
    cur = node
    while cur is not None:
        if cur.type == "identifier":
            return _node_text(cur, source_bytes).strip()
        if cur.type == "generic_name":
            first = None
            for ch in cur.children:
                if ch.type in ("identifier", "qualified_name"):
                    first = ch
                    break
            cur = first
            continue
        if cur.type == "member_access_expression":
            cur = cur.child_by_field_name("expression")
            continue
        if cur.type == "qualified_name":
            return _node_text(cur, source_bytes).split(".")[0].strip()
        return ""
    return ""


def _enclosing_callable(node: Node, source_bytes: bytes) -> str:
    """Simple name of the method/constructor enclosing ``node`` ("" if none)."""
    cur = node.parent
    while cur is not None:
        if cur.type in ("method_declaration", "constructor_declaration"):
            ident = cur.child_by_field_name("name")
            if ident is not None:
                return _node_text(ident, source_bytes).strip()
        cur = cur.parent
    return ""


def _is_inside_throw(node: Node) -> bool:
    """True when ``node`` sits inside a ``throw`` statement (error UI string)."""
    cur = node.parent
    while cur is not None:
        if cur.type == "throw_statement":
            return True
        if cur.type in ("method_declaration", "constructor_declaration"):
            return False
        cur = cur.parent
    return False


class CSharpExtractor:
    """Tree-sitter extractor for ``.cs`` files (namespaces, classes, methods)."""

    extensions: tuple[str, ...] = (".cs",)
    # .NET build output; "bin" is already covered by BASE_EXCLUDED_DIRS.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"obj"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"csharp": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(CS_LANGUAGE)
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
        namespace_stack: list[str] = []
        type_stack: list[str] = []
        #: Parallel stack of the enclosing types' generic parameter names, so
        #: members of `Num<T>` never leak `T` into uses_type.
        tp_stack: list[frozenset[str]] = []

        def active_type_params() -> frozenset[str]:
            acc: set[str] = set()
            for tp in tp_stack:
                acc |= tp
            return frozenset(acc)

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

        def owner_name() -> str:
            return type_stack[-1] if type_stack else ""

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
            """Collect ``calls`` / ``uses_type`` (object creation) / UI strings."""
            node_type = node.type

            if node_type == "invocation_expression":
                # `calls` relation bornée (même heuristique que Go/Java) :
                # enregistrée seulement quand le premier segment du callee est
                # un identifiant simple en majuscule (`Validator.Check(t)`).
                # Les appels sur variable (`obj.Method()`) et les fonctions
                # locales sont volontairement ignorés. Pas de résolution FQN
                # (`target_fqn` vide) : le canal graphe retombe sur le nom
                # simple.
                fe = node.child_by_field_name("function")
                if fe is not None and fe.type == "member_access_expression":
                    first = _first_segment(
                        fe.child_by_field_name("expression"), source_bytes
                    )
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

            if node_type == "object_creation_expression":
                # `new Token(...)` : le type construit est un usage.
                for ch in node.children:
                    if ch.type in ("identifier", "generic_name", "qualified_name"):
                        extract_types(ch, owner_name(), frozenset())
                        break
                for child in node.children:
                    scan_body(child)
                return

            if node_type in ("string_literal", "verbatim_string_literal"):
                # Take the FULL literal text (the `*_content` child stops at
                # escape sequences); strip the surrounding quotes.
                raw = _node_text(node, source_bytes)
                val = raw[1:-1] if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"' else raw
                if node_type == "verbatim_string_literal" and val.startswith("@"):
                    val = val[1:]
                maybe_ui_string(node, val)
                return

            if node_type == "interpolated_string_expression":
                raw = _node_text(node, source_bytes)
                val = raw
                if val.startswith("$") and len(val) >= 2 and val[1] == '"':
                    val = val[2:-1] if val.endswith('"') else val[2:]
                elif len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                    val = val[1:-1]
                maybe_ui_string(node, val)
                return

            for child in node.children:
                scan_body(child)

        def process_type_declaration(node: Node, indent: str = "") -> None:
            name_node = node.child_by_field_name("name")
            name = (
                _node_text(name_node, source_bytes).strip()
                if name_node is not None
                else "<anonymous>"
            )
            doc = _preceding_doc(node, source_bytes)
            type_params = _type_parameter_names(node, source_bytes)
            sig = _type_signature(node, source_bytes)

            # Attributes -> uses_type (owner = the decorated type).
            attr_list = _child_by_type(node, "attribute_list")
            if attr_list is not None:
                for attr in attr_list.children:
                    if attr.type != "attribute":
                        continue
                    for ch in attr.children:
                        if ch.type in ("identifier", "qualified_name", "generic_name"):
                            extract_types(ch, name, type_params | active_type_params())
                            break

            # base_list : heuristique I+majuscule -> implements, sinon extends
            # (impossible de distinguer classe de base et interface sans
            # résolution de types complète). Les interfaces héritent d'autres
            # interfaces -> extends (parité Java).
            is_interface = node.type == "interface_declaration"
            base_names = _base_entries(node, source_bytes)
            base_params = type_params | active_type_params()
            for tname in base_names:
                relation = "extends"
                if not is_interface and _is_interface_name(tname):
                    relation = "implements"
                add_relation(name, relation, tname, type_params=base_params)
            # Les types du base_list comptent aussi comme usages (parité
            # Java : `extends`/`implements` + champ vers le type).
            if not is_interface:
                for tname in base_names:
                    add_relation(name, "uses_type", tname, type_params=base_params)

            # Generic constraints (`where T : IComparable`) -> uses_type.
            for cons in node.children:
                if cons.type == "type_parameter_constraints_clause":
                    for ch in cons.children:
                        if ch.type == "type_parameter_constraint":
                            extract_types(ch, name, base_params)

            body_kind = {
                "class_declaration": "cs_class",
                "interface_declaration": "cs_interface",
                "struct_declaration": "cs_struct",
                "record_declaration": "cs_record",
                "enum_declaration": "cs_enum",
            }[node.type]

            body = _child_by_type(node, "declaration_list")
            members_node = body or _child_by_type(node, "enum_member_declaration_list")

            # Skeleton.
            if members_node is None:
                # Positional record without body (`record Point(int X);`).
                skeleton_lines.append(f"{indent}{sig};")
            elif node.type == "enum_declaration":
                names = [
                    _collapse(_node_text(m, source_bytes)).split("=")[0].strip()
                    for m in members_node.children
                    if m.type == "enum_member_declaration"
                ]
                skeleton_lines.append(f"{indent}{sig} {{ {', '.join(names[:24])} }}")
            else:
                skeleton_lines.append(f"{indent}{sig} {{")

            # Members.
            if body is not None:
                type_stack.append(name)
                tp_stack.append(type_params)
                for member in body.children:
                    m_type = member.type
                    if m_type in _TYPE_DECLARATIONS:
                        process_type_declaration(member, indent + "  ")
                        continue
                    if m_type in ("method_declaration", "constructor_declaration"):
                        process_callable(member, skeleton_indent=indent + "  ")
                        continue
                    if m_type == "field_declaration":
                        fld = _collapse(_node_text(member, source_bytes)).rstrip(";")
                        skeleton_lines.append(f"{indent}  {fld[:160]};")
                        vd = _child_by_type(member, "variable_declaration")
                        if vd is not None:
                            for ch in vd.children:
                                if ch.type != "variable_declarator":
                                    extract_types(ch, name, active_type_params())
                        continue
                    if m_type == "property_declaration":
                        skeleton_lines.append(
                            f"{indent}  {_collapse(_node_text(member, source_bytes))[:160]}"
                        )
                        ptype = member.child_by_field_name("type")
                        if ptype is not None:
                            extract_types(ptype, name, active_type_params())
                        continue
                type_stack.pop()
                tp_stack.pop()
                skeleton_lines.append(f"{indent}}}")

            full_text = _node_text(node, source_bytes)
            symbols.append(
                ExtractedSymbol(
                    # Ancestors only: the stack was popped after members.
                    parent_name=".".join(type_stack),
                    name=name,
                    symbol_type=body_kind,
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:1500],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"\n{name}\n{sig}\n{doc}\n{full_text}"),
                )
            )

        def process_callable(node: Node, skeleton_indent: str = "") -> None:
            name_node = node.child_by_field_name("name")
            name = (
                _node_text(name_node, source_bytes).strip()
                if name_node is not None
                else "<init>"
            )
            is_ctor = node.type == "constructor_declaration"
            parent_name = ".".join(type_stack)
            sig = _method_signature(node, source_bytes)
            doc = _preceding_doc(node, source_bytes)
            # Own type parameters plus those inherited from enclosing types
            # (`void M(U x)` inside `Num<T>`: both T and U are noise).
            type_params = _type_parameter_names(node, source_bytes) | active_type_params()
            full_text = _node_text(node, source_bytes)
            start_l = node.start_point[0] + 1
            end_l = node.end_point[0] + 1
            skeleton_lines.append(f"{skeleton_indent}{sig}")

            # Parameter + return types (owner = enclosing type, comme Go).
            owner = owner_name() or name
            pl = node.child_by_field_name("parameters")
            if pl is not None:
                for param in pl.children:
                    if param.type != "parameter":
                        continue
                    ptype = param.child_by_field_name("type")
                    if ptype is not None:
                        extract_types(ptype, owner, type_params)
            returns = node.child_by_field_name("returns")
            if returns is not None:
                extract_types(returns, owner, type_params)
            # Constraint types (`where U : IComparable`) -> uses_type du type
            # déclarant, par cohérence avec les types de paramètres.
            for cons in node.children:
                if cons.type == "type_parameter_constraints_clause":
                    for ch in cons.children:
                        if ch.type == "type_parameter_constraint":
                            extract_types(ch, owner, type_params)

            symbols.append(
                ExtractedSymbol(
                    parent_name=parent_name,
                    name=name,
                    symbol_type="cs_constructor" if is_ctor else "cs_method",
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

            body = node.child_by_field_name("body")
            if body is not None:
                scan_body(body)

        def record_import(directive: Node) -> None:
            # `using X;` / `using A.B.C;` ; alias : `using A = X.Y;` -> cible ;
            # `using static N.M;` -> N.M.
            eq: Node | None = None
            for ch in directive.children:
                if ch.type == "=":
                    eq = ch
                    break
            if eq is not None:
                for ch in directive.children:
                    if ch.start_byte > eq.end_byte and ch.type in (
                        "identifier",
                        "qualified_name",
                    ):
                        imports.append(_node_text(ch, source_bytes).strip())
                        return
            else:
                for ch in directive.children:
                    if ch.type in ("identifier", "qualified_name"):
                        imports.append(_node_text(ch, source_bytes).strip())
                        return

        def process_namespace(container: Node) -> None:
            """Walk a namespace (or file) container: usings, nested namespaces,
            type declarations. Order-independent: declarations are collected
            then processed, so a type before a nested namespace still works."""
            nonlocal package_name
            declarations: list[Node] = []
            for child in container.children:
                node_type = child.type
                if node_type == "using_directive":
                    record_import(child)
                    continue
                if node_type in (
                    "file_scoped_namespace_declaration",
                    "namespace_declaration",
                ):
                    name_node = child.child_by_field_name("name")
                    ns_name = (
                        _node_text(name_node, source_bytes).strip()
                        if name_node is not None
                        else ""
                    )
                    if ns_name:
                        namespace_stack.append(ns_name)
                        if not package_name:
                            package_name = ns_name
                    if node_type == "file_scoped_namespace_declaration":
                        # Children are direct (no declaration_list wrapper).
                        process_namespace(child)
                    else:
                        inner = child.child_by_field_name("body")
                        process_namespace(inner if inner is not None else child)
                    if ns_name:
                        namespace_stack.pop()
                    continue
                if node_type in _TYPE_DECLARATIONS or node_type in (
                    "method_declaration",
                    "constructor_declaration",
                ):
                    declarations.append(child)
            for decl in declarations:
                if decl.type in _TYPE_DECLARATIONS:
                    process_type_declaration(decl)
                else:
                    process_callable(decl)

        process_namespace(root)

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
            language="csharp",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )