"""Tree-sitter Prisma extractor with AST relations and compact skeletons.

Reuses the ``tree-sitter-prisma`` grammar (git dependency pinned to ``v1.6.0``
— the package is not published on PyPI), following the same pattern as
``cpp_extractor.py``: no hand-rolled parser. Symbol types follow the
per-language prefix convention (``prisma_model``, ``prisma_field``, ...).

Prisma-specific notes:

- A schema is declarative: no functions, no call sites, no inheritance. The
  only relation emitted is ``uses_type`` (field types of a model, which is
  how ``@relation`` links surface); enum members and block attributes
  (``@@index``, ``@@unique``, ``@@map``, ``@@id``) live in the skeleton only
  (C# precedent: enum members are not symbols).
- Legacy ``type`` / ``view`` declarations (removed in Prisma 5 but still
  parsed by the grammar) map to ``prisma_model`` like ``model``.
- Built-in scalar types (``Int``, ``String``, ``DateTime``, ``Json``,
  ``Unsupported``, ...) never make interesting ``uses_type`` targets; enum
  type names (``Role``) do.
- ``///`` lines are doc comments (``comment`` nodes); ``//`` lines are
  developer comments (``developer_comment`` nodes) and are never attached as
  documentation.
- Multi-line ``\"\"\"`` strings are NOT supported by the grammar: they parse
  as ERROR nodes and error recovery skips them, so the extractor never raises
  on them (nor on truncated/broken schemas).
"""

from __future__ import annotations

from typing import ClassVar

import tree_sitter_prisma
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

PRISMA_LANGUAGE = Language(tree_sitter_prisma.language())

#: Declaration node types mapping to ``prisma_model``: ``type``/``view`` are
#: legacy forms (removed in Prisma 5) that the grammar still parses.
_MODEL_DECLARATIONS = frozenset({"model_declaration", "type_declaration", "view_declaration"})

#: Configuration blocks (``datasource`` / ``generator``) -> ``prisma_config``.
_CONFIG_DECLARATIONS = frozenset({"datasource_declaration", "generator_declaration"})

#: Prisma built-in scalar types — never interesting ``uses_type`` targets.
_IGNORED_TYPES = frozenset(
    {
        "Int",
        "BigInt",
        "Float",
        "Decimal",
        "Boolean",
        "String",
        "Bytes",
        "DateTime",
        "Json",
        "Unsupported",
    }
)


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
    """Drop the ``///`` marker from a Prisma doc comment."""
    s = txt.strip()
    if s.startswith("///"):
        s = s[3:]
    return s.strip()


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect the ``///`` doc comments immediately preceding ``node``.

    Only ``comment`` nodes (``///``) count: ``developer_comment`` nodes
    (``//``) are inline notes and are never attached as documentation. The
    grammar does not attach comments to declarations, so comments are found
    by walking ``prev_sibling``; only adjacent comments count (a blank line
    between the comment and the declaration breaks the association),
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
        cur = cur.prev_sibling
    docs.reverse()
    return "\n".join(docs).strip()


def _header_sig(node: Node, source_bytes: bytes) -> str:
    """Collapsed declaration text up to (and excluding) the opening brace.

    ``model User {`` -> ``model User``; works for the legacy ``type``/``view``
    forms too (the real keyword is kept, not re-derived from the node type).
    """
    raw = _node_text(node, source_bytes)
    brace = raw.find("{")
    return _collapse(raw if brace == -1 else raw[:brace])


def _field_type_name(col: Node, source_bytes: bytes) -> str:
    """Type name of a ``column_declaration`` (its ``column_type`` child).

    ``column_type`` wraps the name identifier plus optional ``?`` (``maybe``)
    and ``[]`` (``array``) markers; only the identifier is the type name.
    """
    ct = _child_by_type(col, "column_type")
    if ct is None:
        return ""
    for ch in ct.children:
        if ch.type == "identifier":
            return _node_text(ch, source_bytes).strip()
    return ""


class PrismaExtractor:
    """Tree-sitter extractor for Prisma schema files."""

    extensions: tuple[str, ...] = (".prisma",)
    #: Prisma tooling (``prisma generate``/``migrate``) writes no build
    #: artifacts inside source trees that matter here.
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"prisma": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(PRISMA_LANGUAGE)
        source_bytes = text.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        root = tree.root_node

        relations: list[ExtractedRelation] = []
        symbols: list[ExtractedSymbol] = []
        skeleton_lines: list[str] = []

        def add_relation(source: str, relation: str, target: str) -> None:
            if not source or not target:
                return
            relations.append(ExtractedRelation(source, relation, target))

        def add_symbol(
            node: Node,
            parent: str,
            name: str,
            symbol_type: str,
            sig: str,
            doc: str,
        ) -> None:
            full_text = _node_text(node, source_bytes)
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=name,
                    symbol_type=symbol_type,
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(f"{parent}\n{sig}\n{doc}\n{full_text}"),
                )
            )

        def process_field(node: Node, owner: str, indent: str) -> None:
            """``column_declaration`` -> prisma_field + uses_type on its type."""
            name_node = _child_by_type(node, "identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _collapse(_node_text(node, source_bytes))
            doc = _preceding_doc(node, source_bytes)
            add_symbol(node, owner, name, "prisma_field", sig, doc)
            skeleton_lines.append(f"{indent}{sig[:160]}")
            # Field type -> uses_type (built-in scalars excluded; this is how
            # @relation links surface — the field's own type names the target
            # model, the references: list only names fields of that model).
            tname = _field_type_name(node, source_bytes)
            if tname and tname not in _IGNORED_TYPES:
                add_relation(owner, "uses_type", tname)

        def process_model(node: Node, indent: str) -> None:
            """``model``/``type``/``view`` declaration -> prisma_model."""
            name_node = _child_by_type(node, "identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _header_sig(node, source_bytes)
            doc = _preceding_doc(node, source_bytes)
            # Prisma schemas declare no namespace and no package: symbols are
            # file-level (empty parent_name), like the flat C++ case.
            add_symbol(node, "", name, "prisma_model", sig, doc)
            skeleton_lines.append(f"{indent}{sig[:160]} {{")
            body = _child_by_type(node, "statement_block")
            if body is not None:
                for member in body.children:
                    if member.type == "column_declaration":
                        process_field(member, name, indent + "  ")
                    elif member.type == "block_attribute_declaration":
                        # @@index/@@unique/@@map/@@id: skeleton-only metadata.
                        attr = _collapse(_node_text(member, source_bytes))
                        if attr:
                            skeleton_lines.append(f"{indent}  {attr[:160]}")
                    # comments and ERROR/MISSING nodes are intentionally skipped.
            skeleton_lines.append(f"{indent}}}")

        def process_enum(node: Node, indent: str) -> None:
            """``enum`` declaration -> prisma_enum; members live in the skeleton."""
            name_node = _child_by_type(node, "identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _header_sig(node, source_bytes)
            doc = _preceding_doc(node, source_bytes)
            member_names: list[str] = []
            block = _child_by_type(node, "enum_block")
            if block is not None:
                for ch in block.children:
                    if ch.type != "enumeral":  # grammar's own spelling
                        continue
                    for sub in ch.children:
                        if sub.type == "identifier":
                            member_names.append(_node_text(sub, source_bytes).strip())
                            break
            add_symbol(node, "", name, "prisma_enum", sig, doc)
            if member_names:
                skeleton_lines.append(
                    f"{indent}{sig[:160]} {{ {', '.join(member_names[:24])} }}"
                )
            else:
                skeleton_lines.append(f"{indent}{sig[:160]} {{")

        def process_config(node: Node, indent: str) -> None:
            """``datasource``/``generator`` block -> prisma_config symbol."""
            name_node = _child_by_type(node, "identifier")
            if name_node is None:
                return
            name = _node_text(name_node, source_bytes).strip()
            if not name:
                return
            sig = _header_sig(node, source_bytes)
            doc = _preceding_doc(node, source_bytes)
            add_symbol(node, "", name, "prisma_config", sig, doc)
            # Config bodies are small: emit the collapsed one-liner.
            skeleton_lines.append(f"{indent}{_collapse(_node_text(node, source_bytes))[:160]}")

        def process_root(container: Node) -> None:
            for member in container.children:
                t = member.type
                if t in _MODEL_DECLARATIONS:
                    process_model(member, "")
                elif t == "enum_declaration":
                    process_enum(member, "")
                elif t in _CONFIG_DECLARATIONS:
                    process_config(member, "")
                # comments, ERROR/MISSING nodes (e.g. unsupported multi-line
                # """ strings): intentionally skipped.

        process_root(root)

        class_skeleton = "\n".join(skeleton_lines)[:4200]
        # Déduplique par (source, relation, cible, méthode) en gardant la
        # première occurrence (cf. cpp_extractor.py).
        deduped: dict[tuple[str, str, str, str], ExtractedRelation] = {}
        for rel in relations:
            deduped.setdefault(
                (rel.source_class, rel.relation, rel.target_type, rel.source_method), rel
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="prisma",
            file_role=classify_file_role(rel_path),
            package_name="",
            class_skeleton=class_skeleton,
            imports=[],
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=[],
        )