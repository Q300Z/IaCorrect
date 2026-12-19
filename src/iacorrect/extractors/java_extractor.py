"""Tree-sitter Java extractor with AST-based generic type relations and compact skeletons."""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_java
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

JAVA_LANGUAGE = Language(tree_sitter_java.language())

_TYPE_DECL_NODES = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
    }
)
_CALLABLE_NODES = frozenset({"method_declaration", "constructor_declaration"})
_COMMENT_NODES = frozenset({"block_comment", "line_comment"})
_PKG_RE = re.compile(r"^\s*package\s+")
_IMP_RE = re.compile(r"^\s*import\s+(?:static\s+)?")
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)
_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)

_IGNORED_TYPES = frozenset(
    {
        "int",
        "long",
        "short",
        "byte",
        "float",
        "double",
        "boolean",
        "char",
        "void",
        "String",
        "Object",
        "Integer",
        "Long",
        "Boolean",
        "Double",
        "Float",
        "Byte",
        "Short",
        "Character",
        "List",
        "ArrayList",
        "LinkedList",
        "Map",
        "HashMap",
        "ConcurrentHashMap",
        "LinkedHashMap",
        "Set",
        "HashSet",
        "Collection",
        "Optional",
        "CompletableFuture",
        "Future",
        "AtomicReference",
        "AtomicInteger",
        "AtomicLong",
        "Class",
        "Throwable",
        "Exception",
        "Logger",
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


def _extract_ast_type_names(
    node: Node, source_bytes: bytes, include_type_args: bool = True
) -> list[str]:
    """Extract clean type names from AST nodes without breaking on commas inside generics."""
    found: list[str] = []

    def visit(n: Node) -> None:
        if n.type == "type_identifier":
            name = _node_text(n, source_bytes).strip()
            if name:
                found.append(name)
            return
        if n.type == "scoped_type_identifier":
            # Take last type_identifier segment (e.g. Outer.Inner -> Inner)
            last = _node_text(n, source_bytes).split(".")[-1].strip()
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


def _build_signature(node: Node, source_bytes: bytes) -> str:
    body = _child_by_type(node, "block") or _child_by_type(node, "constructor_body")
    end_b = body.start_byte if body is not None else node.end_byte
    sig = source_bytes[node.start_byte : end_b].decode("utf-8", errors="replace")
    return " ".join(sig.split()).rstrip("{").strip()


def _is_inside_throw(node: Node) -> bool:
    cur = node.parent
    while cur is not None:
        if cur.type == "throw_statement":
            return True
        if cur.type in _CALLABLE_NODES or cur.type in _TYPE_DECL_NODES:
            return False
        cur = cur.parent
    return False


def _is_trivial_accessor(name: str, start_l: int, end_l: int) -> bool:
    return (end_l - start_l <= 5) and (name.startswith(("get", "set", "is")) and len(name) > 3)


def _resolve_calls_fqn(recv: str, imports: list[str], package_name: str) -> str:
    """Resolve the simple receiver of a ``calls`` relation to a fully qualified name.

    Simplified Java visibility rules, in order:

    1. explicit single-type import (``import a.b.Recv;`` — also covers nested
       ``import a.b.Outer.Recv;``);
    2. static import (``import static a.b.Recv.member;`` → class ``a.b.Recv``);
    3. same-package implicit visibility (``package p;`` → ``p.Recv``).

    Wildcard imports (``import a.b.*;``) are ambiguous and ignored; an
    unresolvable well-known type (``java.lang.String`` with no import) yields
    the same-package guess, which simply misses the file maps and falls back
    to the simple-name path at query time. Returns "" when nothing qualifies.
    """
    for imp in imports:
        parts = imp.split(".")
        if parts[-1] == recv:
            return imp
    for imp in imports:
        parts = imp.split(".")
        if len(parts) >= 3 and parts[-2] == recv:
            return ".".join(parts[:-1])
    if package_name:
        return f"{package_name}.{recv}"
    return ""


def _enclosing_method_name(node: Node, source_bytes: bytes) -> str:
    """Return the simple name of the method (or ``<init>``) enclosing ``node``.

    Walks up the ancestor chain to the nearest callable declaration so a `calls`
    relation can record *which* method made the call. Returns "" when the node
    is not inside any method/constructor (e.g. a field initializer).
    """
    cur = node.parent
    while cur is not None:
        if cur.type in _CALLABLE_NODES:
            ident = _child_by_type(cur, "identifier")
            if ident is not None:
                return _node_text(ident, source_bytes)
            return "<init>"
        cur = cur.parent
    return ""


class JavaExtractor:
    extensions: tuple[str, ...] = (".java",)
    # Build artifacts generated by Maven/Gradle toolchains.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"target", ".mvn", ".gradle", "build"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset({".class", ".jar", ".war"})
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"java": 4}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(JAVA_LANGUAGE)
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

        for child in root.children:
            if child.type == "package_declaration":
                raw_pkg = _node_text(child, source_bytes)
                package_name = _PKG_RE.sub("", raw_pkg).rstrip(";").strip()
                if package_name:
                    skeleton_lines.append(f"package {package_name};")
            elif child.type == "import_declaration":
                raw_imp = _node_text(child, source_bytes)
                imp = _IMP_RE.sub("", raw_imp).rstrip(";").strip()
                if imp:
                    imports.append(imp)

        def _collect_type_relations(node: Node, cls_name: str) -> None:
            for ch in node.children:
                if ch.type == "superclass":
                    for t in _extract_ast_type_names(ch, source_bytes, include_type_args=False):
                        relations.append(ExtractedRelation(cls_name, "extends", t))
                elif ch.type in ("super_interfaces", "extends_interfaces"):
                    rel_kind = "extends" if node.type == "interface_declaration" else "implements"
                    # Top-level type_list contains each implemented/extended interface
                    tlist = _child_by_type(ch, "type_list") or ch
                    for iface_node in tlist.children:
                        if iface_node.type in (
                            "type_identifier",
                            "generic_type",
                            "scoped_type_identifier",
                        ):
                            for t in _extract_ast_type_names(
                                iface_node, source_bytes, include_type_args=False
                            ):
                                relations.append(ExtractedRelation(cls_name, rel_kind, t))

        def walk(node: Node, class_stack: list[str]) -> None:
            if node.type in _TYPE_DECL_NODES:
                ident = _child_by_type(node, "identifier")
                cls_name = _node_text(ident, source_bytes) if ident else "<anonymous>"
                qualified = ".".join([*class_stack, cls_name])
                doc = _preceding_comment(node, source_bytes)
                body_node = (
                    _child_by_type(node, "class_body")
                    or _child_by_type(node, "interface_body")
                    or _child_by_type(node, "enum_body")
                    or _child_by_type(node, "annotation_type_body")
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
                _collect_type_relations(node, cls_name)

                skeleton_lines.append(sig + " {")
                if body_node is not None:
                    for member in body_node.children:
                        if member.type == "field_declaration":
                            eq_byte: int | None = None
                            for fc in member.children:
                                if fc.type == "variable_declarator":
                                    eq_node = _child_by_type(fc, "=")
                                    if eq_node is not None:
                                        eq_byte = eq_node.start_byte
                                        break
                            if eq_byte is not None:
                                raw_field = source_bytes[member.start_byte : eq_byte].decode(
                                    "utf-8", errors="replace"
                                )
                                f_txt = " ".join(raw_field.split()) + ";"
                            else:
                                f_txt = " ".join(_node_text(member, source_bytes).split())
                            skeleton_lines.append(f"  {f_txt[:160]}")
                            for fc in member.children:
                                if fc.type in (
                                    "type_identifier",
                                    "generic_type",
                                    "scoped_type_identifier",
                                ):
                                    for tname in _extract_ast_type_names(
                                        fc, source_bytes, include_type_args=True
                                    ):
                                        relations.append(
                                            ExtractedRelation(cls_name, "uses_type", tname)
                                        )
                                    break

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

            if node.type in _CALLABLE_NODES:
                ident = _child_by_type(node, "identifier")
                name = _node_text(ident, source_bytes) if ident else "<init>"
                parent_name = ".".join(class_stack)
                sig = _build_signature(node, source_bytes)
                doc = _preceding_comment(node, source_bytes)
                full_text = _node_text(node, source_bytes)
                sym_type = "constructor" if node.type == "constructor_declaration" else "method"
                start_l = node.start_point[0] + 1
                end_l = node.end_point[0] + 1

                # Keep skeleton focused on business methods & constructors (omit trivial getters/setters)
                if not _is_trivial_accessor(name, start_l, end_l):
                    skeleton_lines.append(f"  {sig};")

                if class_stack:
                    cls_name = class_stack[-1]
                    for ch in node.children:
                        if ch.type in (
                            "type_identifier",
                            "generic_type",
                            "scoped_type_identifier",
                            "array_type",
                            "formal_parameters",
                        ):
                            for tname in _extract_ast_type_names(
                                ch, source_bytes, include_type_args=True
                            ):
                                relations.append(ExtractedRelation(cls_name, "uses_type", tname))

                symbols.append(
                    ExtractedSymbol(
                        parent_name=parent_name,
                        name=name,
                        symbol_type=sym_type,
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

            if node.type == "object_creation_expression":
                if class_stack:
                    cls_name = class_stack[-1]
                    for ch in node.children:
                        if ch.type in (
                            "type_identifier",
                            "generic_type",
                            "scoped_type_identifier",
                        ):
                            for tname in _extract_ast_type_names(
                                ch, source_bytes, include_type_args=True
                            ):
                                relations.append(ExtractedRelation(cls_name, "uses_type", tname))
                            break
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type == "method_invocation":
                # `calls` relation bornée : l'appel est attribué à la classe
                # englobante uniquement quand le récepteur est un identifiant
                # simple commençant par une majuscule (convention Java : appel
                # statique ou de type). `this.foo()`, `foo()`, `a.b().c()` et
                # `System.out.println()` (field_access) sont volontairement
                # ignorés. La cible est résolue en FQN (import explicite >
                # visibilité même paquet) pour désambiguïser les homonymes, et
                # la méthode englobante + la ligne sont enregistrées pour le
                # drill-down « que la méthode M appelle-t-elle ? ».
                if class_stack:
                    obj = node.child_by_field_name("object")
                    if obj is not None and obj.type == "identifier":
                        recv = _node_text(obj, source_bytes)
                        if recv and recv[0].isupper():
                            relations.append(
                                ExtractedRelation(
                                    class_stack[-1],
                                    "calls",
                                    recv,
                                    target_fqn=_resolve_calls_fqn(
                                        recv, imports, package_name
                                    ),
                                    source_method=_enclosing_method_name(
                                        node, source_bytes
                                    ),
                                    line_start=node.start_point[0] + 1,
                                )
                            )
                for child in node.children:
                    walk(child, class_stack)
                return

            if node.type in ("string_literal", "text_block"):
                val = _node_text(node, source_bytes).strip()
                if val.startswith('"""') and val.endswith('"""') and len(val) >= 6:
                    val = val[3:-3].strip()
                elif len(val) >= 2 and val.startswith('"') and val.endswith('"'):
                    val = val[1:-1]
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
                                key=".".join(class_stack),
                                text=val[:300],
                            )
                        )
                return

            for child in node.children:
                walk(child, class_stack)

        walk(root, [])
        class_skeleton = "\n".join(skeleton_lines)[:4200]
        # Déduplique par (classe, relation, cible, méthode) en gardant la
        # première occurrence : plusieurs sites d'appel d'une même méthode
        # vers une même cible ne produisent qu'une ligne (line_start = premier
        # site, cf. base.py). Les relations de classe (source_method vide)
        # gardent exactement la granularité précédente ; pour `calls`, deux
        # méthodes différentes appelant la même cible restent distinguées.
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="java",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )
