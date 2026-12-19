"""Tree-sitter Elixir extractor with AST relations and compact skeletons.

Reuses the official ``tree-sitter-elixir`` grammar from PyPI (same pattern
as ``go_extractor.py``): no hand-rolled parser. Symbol types follow the
per-language prefix convention (``ex_module``, ``ex_function``, ...).

Elixir-specific notes:

- Everything (modules, functions, directives) is a generic ``call`` node
  whose first child is the defining identifier (``defmodule``, ``def``,
  ``use``, ...), so dispatch is identifier-based.
- Modules: ``defmodule Acme.Auth.Token do ... end`` -> ``ex_module`` with
  ``name`` = last segment (simple name), ``parent_name`` = dotted path of
  enclosing modules for nested modules (``Outer.Inner``), like C#/Java.
  ``package_name`` = the outermost module's dotted name.
- Functions: ``def`` / ``defp`` / ``defdelegate`` / ``defguard(p)`` ->
  ``ex_function``; ``defmacro`` / ``defmacrop`` -> ``ex_macro``.
  ``parent_name`` = the dotted module name. One-line ``do:`` bodies and
  ``when`` guards are both handled.
- Elixir has no inheritance: ``use X`` (behaviour injection) emits a
  ``uses_type`` relation on the module; ``alias`` / ``import`` / ``require``
  feed ``imports``. There is no ``extends``/``implements`` in this language.
- Doc comments: ``@moduledoc`` / ``@doc`` attributes (heredoc or plain
  string) and adjacent ``#`` comments, adjacency by line (a blank line
  breaks the association), mirroring ``go_extractor``.
- ``calls`` is bounded: ``Module.func(...)`` (``dot`` node whose first
  segment is an uppercase identifier — the Elixir module-name convention)
  emits ``calls`` with **no FQN resolution** (``target_fqn`` empty), like
  Go/Rust/Java/C#. Bare local calls are intentionally ignored.
- Function bodies are scanned for bounded ``calls`` and UI strings
  (route/error/literal) with the same thresholds as Go/C#.
- ``@spec`` / ``@type`` attributes are typespecs, not symbols; they are
  skipped (Elixir is dynamically typed at the AST level).
"""

from __future__ import annotations

import re
from typing import ClassVar

import tree_sitter_elixir
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)

EX_LANGUAGE = Language(tree_sitter_elixir.language())

#: def-forms defining a function (public or private).
_FUNCTION_DEFS = frozenset(
    {"def", "defp", "defdelegate", "defguard", "defguardp"}
)
#: def-forms defining a macro.
_MACRO_DEFS = frozenset({"defmacro", "defmacrop"})
#: Module-level directives feeding imports / uses_type.
_DIRECTIVES = frozenset({"use", "alias", "import", "require"})
#: Attributes carrying documentation.
_DOC_ATTRS = frozenset({"doc", "moduledoc"})

_ERR_RE = re.compile(
    r"(?:error|exception|invalid|missing|failed|cannot|unable|null|expired|unauthorized|forbidden)",
    re.I,
)
_URL_RE = re.compile(r"https?://|/(?:[a-z0-9_.-]+/)+[a-z0-9_.-]*", re.I)


def _node_text(node: Node, source_bytes: bytes) -> str:
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _first_identifier(node: Node, source_bytes: bytes) -> str:
    """First ``identifier`` child of a ``call`` node (the defining keyword)."""
    for child in node.children:
        if child.type == "identifier":
            return _node_text(child, source_bytes).strip()
    return ""


def _strip_string_quotes(raw: str) -> str:
    """Strip surrounding double-quote delimiters (one or three) from a literal."""
    if raw.startswith('"""') and raw.endswith('"""') and len(raw) >= 6:
        return raw[3:-3]
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return raw[1:-1]
    return raw


def _string_value(node: Node, source_bytes: bytes) -> str:
    """Full literal text (``quoted_content`` stops at escapes), unquoted."""
    return _strip_string_quotes(_node_text(node, source_bytes))


def _find_string(node: Node) -> Node | None:
    """First ``string`` descendant of ``node`` (doc/attribute content)."""
    stack = [node]
    while stack:
        cur = stack.pop()
        if cur.type == "string":
            return cur
        stack.extend(reversed(cur.children))
    return None


def _call_name(call: Node, source_bytes: bytes) -> str:
    """Name of the function defined/called by a ``call`` node.

    ``def start_link(opts)`` / ``def validate(t) when ...`` -> the signature
    call's identifier inside ``arguments`` (guards wrap it in a
    ``binary_operator``); ``defp double(x), do: ...`` likewise.
    """
    for child in call.children:
        if child.type == "call":
            ident = _first_identifier(child, source_bytes)
            if ident:
                return ident
    args = None
    for child in call.children:
        if child.type == "arguments":
            args = child
            break
    if args is not None:
        sig = _signature_call(args)
        if sig is not None:
            if sig.type == "identifier":
                return _node_text(sig, source_bytes).strip()
            return _first_identifier(sig, source_bytes)
    return ""


def _sig_end(call: Node, source_bytes: bytes) -> int:
    """Byte offset where the signature ends (before ``do``/``do:`` body)."""
    end = call.end_byte
    for child in call.children:
        if child.type in ("do_block", "keywords"):
            end = min(end, child.start_byte)
    return end


def _signature(call: Node, source_bytes: bytes) -> str:
    """``def start_link(opts \\\\ [])`` / ``def validate(token) when ...``."""
    raw = source_bytes[call.start_byte : _sig_end(call, source_bytes)]
    sig = raw.decode("utf-8", errors="replace").rstrip().rstrip(",")
    return _collapse(sig)


def _do_pair_value(pair: Node) -> Node | None:
    for ch in pair.children:
        if ch.type != "keyword":
            return ch
    return None


def _find_body(call: Node, source_bytes: bytes) -> Node | None:
    """Body node of a function call: ``do_block`` or ``do:`` pair value."""
    for child in call.children:
        if child.type == "do_block":
            return child
        if child.type == "keywords":
            for pair in child.children:
                if pair.type != "pair" or not pair.children:
                    continue
                first = pair.children[0]
                if first.type == "keyword" and _node_text(first, source_bytes).strip().startswith("do:"):
                    return _do_pair_value(pair)
    return None


def _arguments_node(call: Node) -> Node | None:
    for child in call.children:
        if child.type == "arguments":
            return child
    return None


def _signature_call(args: Node | None) -> Node | None:
    """The ``name(params)`` call (or bare identifier) inside a def's arguments.

    ``def validate(token) when is_binary(token)`` wraps it in a
    ``binary_operator``; ``defp double(x), do: ...`` keeps it a direct child;
    zero-arg defs (``def run, do: :ok``) hold a bare ``identifier``.
    """
    if args is None:
        return None
    for child in args.children:
        if child.type in ("call", "identifier"):
            return child
        if child.type == "binary_operator" and child.children:
            first = child.children[0]
            if first.type in ("call", "identifier"):
                return first
    return None


def _preceding_doc(node: Node, source_bytes: bytes) -> str:
    """Collect ``@doc``/``@moduledoc`` content and adjacent ``#`` comments.

    Only line-adjacent items count (a blank line breaks the association),
    mirroring ``go_extractor``. ``@spec``/``@type``/``@moduledoc``-style
    attributes that carry no doc content are skipped but do not break the
    chain (``@doc`` then ``@spec`` then ``def`` is one doc block).
    """
    parts: list[str] = []
    cur = node.prev_sibling
    expected_end = node.start_point[0]  # 0-based line of the declaration
    while cur is not None and cur.type in ("comment", "unary_operator"):
        if cur.end_point[0] != expected_end - 1:
            break
        if cur.type == "comment":
            txt = _node_text(cur, source_bytes).lstrip("#").strip()
            if txt:
                parts.append(txt)
        else:
            inner = _first_identifier_call(cur, source_bytes)
            if inner in _DOC_ATTRS:
                str_node = _find_string(cur)
                if str_node is not None:
                    txt = _string_value(str_node, source_bytes).strip()
                    if txt:
                        parts.append(txt)
        expected_end = cur.start_point[0]
        cur = cur.prev_sibling
    parts.reverse()
    return "\n".join(parts).strip()


def _first_identifier_call(node: Node, source_bytes: bytes) -> str:
    """Identifier of the ``call`` inside a ``@attr ...`` unary_operator."""
    for child in node.children:
        if child.type == "call":
            return _first_identifier(child, source_bytes)
    return ""


def _leading_module_docs(do_block: Node, source_bytes: bytes) -> str:
    """``@moduledoc``/``@doc`` + leading comments of a module body.

    The leading run of comment/attribute children (before the first real
    declaration) is the documentation zone; Elixir convention puts
    ``@moduledoc`` right after ``do``.
    """
    parts: list[str] = []
    children = do_block.children
    start = 0
    # Skip the anonymous ``do`` token that opens the block.
    while start < len(children) and children[start].type == "do":
        start += 1
    for child in children[start:]:
        if child.type not in ("comment", "unary_operator"):
            break
        if child.type == "comment":
            txt = _node_text(child, source_bytes).lstrip("#").strip()
            if txt:
                parts.append(txt)
        else:
            inner = _first_identifier_call(child, source_bytes)
            if inner in _DOC_ATTRS:
                str_node = _find_string(child)
                if str_node is not None:
                    txt = _string_value(str_node, source_bytes).strip()
                    if txt:
                        parts.append(txt)
    return "\n".join(parts).strip()


def _enclosing_function(node: Node, source_bytes: bytes) -> str:
    """Name of the function/macro enclosing ``node`` ("" if none)."""
    cur = node.parent
    while cur is not None:
        if cur.type == "call":
            ident = _first_identifier(cur, source_bytes)
            if ident in _FUNCTION_DEFS or ident in _MACRO_DEFS:
                return _call_name(cur, source_bytes)
        cur = cur.parent
    return ""


def _is_inside_raise(node: Node, source_bytes: bytes) -> bool:
    """True when ``node`` sits inside a ``raise`` call (error UI string)."""
    cur = node.parent
    while cur is not None:
        if cur.type == "call":
            ident = _first_identifier(cur, source_bytes)
            if ident == "raise":
                return True
            if ident in _FUNCTION_DEFS or ident in _MACRO_DEFS:
                return False
        cur = cur.parent
    return False


class ElixirExtractor:
    """Tree-sitter extractor for ``.ex`` / ``.exs`` files (modules, functions)."""

    extensions: tuple[str, ...] = (".ex", ".exs")
    # Mix build artifacts; "deps" holds fetched packages.
    EXCLUDED_DIRS: frozenset[str] = frozenset({"_build", "deps"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"elixir": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        parser = Parser(EX_LANGUAGE)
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
        #: Dotted names of the enclosing modules (Outer.Inner for nesting).
        module_stack: list[str] = []

        def add_relation(
            source: str,
            relation: str,
            target: str,
            *,
            source_method: str = "",
            line_start: int | None = None,
        ) -> None:
            if not source or not target:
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

        def owner_name() -> str:
            return ".".join(module_stack)

        def maybe_ui_string(node: Node, val: str) -> None:
            line = node.start_point[0] + 1
            if len(val) >= 8 and (line, val) not in seen_strings:
                kind = None
                if _URL_RE.search(val):
                    kind = "route"
                elif _is_inside_raise(node, source_bytes) or (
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
                            key=owner_name(),
                            text=val[:300],
                        )
                    )

        def scan_body(node: Node) -> None:
            """Collect bounded ``calls`` and UI strings inside a body."""
            if node.type == "string":
                maybe_ui_string(node, _string_value(node, source_bytes))
                return
            if node.type == "call":
                first = node.children[0] if node.children else None
                if first is not None and first.type == "dot":
                    # `Module.func(...)`: first segment must be an uppercase
                    # identifier (Elixir module-name convention). Bounded
                    # heuristic, no FQN resolution (target_fqn empty).
                    seg = _dot_first_segment(first, source_bytes)
                    if seg and seg[0].isupper() and seg.replace("_", "").isalnum():
                        src_method = _enclosing_function(node, source_bytes)
                        add_relation(
                            owner_name() or src_method,
                            "calls",
                            seg,
                            source_method=src_method,
                            line_start=node.start_point[0] + 1,
                        )
            for child in node.children:
                scan_body(child)

        def _dot_first_segment(dot: Node, source_bytes: bytes) -> str:
            """Leftmost segment of a ``Module.func`` dot node."""
            for child in dot.children:
                if child.type in ("alias", "identifier"):
                    return _node_text(child, source_bytes).split(".")[0].strip()
            return ""

        def process_module(node: Node, indent: str) -> None:
            nonlocal package_name
            args = _arguments_node(node)
            full_name = ""
            if args is not None:
                for child in args.children:
                    if child.type in ("alias", "identifier"):
                        full_name = _node_text(child, source_bytes).strip()
                        break
            if not full_name:
                return
            simple_name = full_name.split(".")[-1]
            doc = ""
            body = None
            for child in node.children:
                if child.type == "do_block":
                    body = child
                    break
            if body is not None:
                doc = _leading_module_docs(body, source_bytes)

            sig = _collapse(
                source_bytes[node.start_byte : _sig_end(node, source_bytes)]
                .decode("utf-8", errors="replace")
                .strip()
            )
            skeleton_lines.append(f"{indent}{sig} do" if body is not None else f"{indent}{sig}")

            parent = ".".join(module_stack)
            module_stack.append(full_name)
            if not package_name:
                package_name = full_name

            if body is not None:
                for member in body.children:
                    if member.type != "call":
                        continue
                    ident = _first_identifier(member, source_bytes)
                    if ident == "defmodule":
                        process_module(member, indent + "  ")
                        continue
                    if ident in _FUNCTION_DEFS or ident in _MACRO_DEFS:
                        process_function(member, indent + "  ")
                        continue
                    if ident in _DIRECTIVES:
                        _record_directive(member, full_name, source_bytes)
                        continue
                    if ident == "defstruct":
                        skeleton_lines.append(
                            f"{indent}  {_collapse(_node_text(member, source_bytes))[:160]}"
                        )
                        continue
            module_stack.pop()
            if body is not None:
                skeleton_lines.append(f"{indent}end")

            full_text = _node_text(node, source_bytes)
            symbols.append(
                ExtractedSymbol(
                    parent_name=parent,
                    name=simple_name,
                    symbol_type="ex_module",
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:1500],
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                    content_hash=sha256_text(
                        f"\n{simple_name}\n{sig}\n{doc}\n{full_text}"
                    ),
                )
            )

        def _record_directive(node: Node, module: str, source_bytes: bytes) -> None:
            ident = _first_identifier(node, source_bytes)
            args = _arguments_node(node)
            target = ""
            if args is not None:
                for child in args.children:
                    if child.type in ("alias", "identifier"):
                        target = _node_text(child, source_bytes).strip()
                        break
            if not target:
                return
            if ident == "use":
                # Behaviour injection: the closest relation Elixir offers
                # (no inheritance syntax). Documented heuristic.
                add_relation(module, "uses_type", target)
            else:
                imports.append(target)

        def process_function(node: Node, indent: str) -> None:
            ident = _first_identifier(node, source_bytes)
            name = _call_name(node, source_bytes)
            if not name:
                return
            sym_type = "ex_macro" if ident in _MACRO_DEFS else "ex_function"
            sig = _signature(node, source_bytes)
            doc = _preceding_doc(node, source_bytes)
            parent_name = owner_name()
            full_text = _node_text(node, source_bytes)
            start_l = node.start_point[0] + 1
            end_l = node.end_point[0] + 1
            # ``def x do ... end`` shows its opener; one-liners ``do:`` and
            # guard-only defs (``defguardp``) keep their signature as-is.
            has_do_block = any(child.type == "do_block" for child in node.children)
            skeleton_lines.append(
                f"{indent}{sig[:160]}{' do' if has_do_block else ''}"
            )

            symbols.append(
                ExtractedSymbol(
                    parent_name=parent_name,
                    name=name,
                    symbol_type=sym_type,
                    signature=sig[:300],
                    doc=doc[:1500],
                    body_preview=full_text[:2000],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(
                        f"{parent_name}\n{sig}\n{doc}\n{full_text}"
                    ),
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

            body = _find_body(node, source_bytes)
            if body is not None:
                scan_body(body)

        def process_container(container: Node) -> None:
            """Walk a root/file container: modules and stray function calls."""
            declarations: list[Node] = []
            for child in container.children:
                if child.type != "call":
                    continue
                ident = _first_identifier(child, source_bytes)
                if ident == "defmodule" or ident in _FUNCTION_DEFS or ident in _MACRO_DEFS:
                    declarations.append(child)
            for decl in declarations:
                ident = _first_identifier(decl, source_bytes)
                if ident == "defmodule":
                    process_module(decl, "")
                else:
                    process_function(decl, "")

        process_container(root)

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
            language="elixir",
            file_role=classify_file_role(rel_path),
            package_name=package_name,
            class_skeleton=class_skeleton,
            imports=sorted(set(imports)),
            relations=list(deduped.values()),
            symbols=symbols,
            ui_strings=ui_strings,
        )