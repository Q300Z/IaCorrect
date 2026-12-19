"""Vue Single File Component (.vue) extractor for <script> and <template> blocks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

import tree_sitter_html
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    classify_file_role,
    sha256_text,
)
from iacorrect.extractors.js_extractor import extract_js_blocks

_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.DOTALL | re.I)
_TEMPLATE_BLOCK_RE = re.compile(r"<template\b[^>]*>(.*)</template>", re.DOTALL | re.I)
_VUE_MACRO_RE = re.compile(
    r"\b(defineProps|defineEmits|defineExpose|definePageMeta|defineModel|defineSlots)\b"
)
_VUE_MACRO_DECL_RE = re.compile(
    r"^[ \t]*(?:const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*)?(defineProps|defineEmits|defineExpose|defineModel|defineSlots)\b[^\n]*",
    re.M,
)
_PASCAL_TAG_RE = re.compile(r"[A-Z][A-Za-z0-9_]*$")

#: Template grammar: .vue templates are parsed with the HTML grammar (it
#: accepts Vue bindings like ``:model-id`` / ``@click`` and ``{{ }}`` text).
_TPL_LANGUAGE = Language(tree_sitter_html.language())
#: Template attributes whose quoted value is a navigation route.
_VUE_ROUTE_ATTRS = frozenset({"to", "href", "action"})
#: Template elements whose text content is indexed as a heading label.
_VUE_HEADING_TAGS = frozenset({"h1", "h2", "h3", "title"})
#: Node types contributing visible text (``entity`` covers ``&amp;`` etc.).
_TEXT_NODES = frozenset({"text", "entity"})


def _node_text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "replace")


def _open_tag(node: Node) -> Node | None:
    for child in node.children:
        if child.type in ("start_tag", "self_closing_tag"):
            return child
    return None


def _tag_of(node: Node) -> str:
    open_tag = _open_tag(node)
    if open_tag is None:
        return ""
    name = next((c for c in open_tag.children if c.type == "tag_name"), None)
    return _node_text(name) if name is not None else ""


def _subtree_text(node: Node) -> str:
    """Visible text of a subtree in document order, tags stripped."""
    parts: list[str] = []

    def walk(n: Node) -> None:
        if n.type in _TEXT_NODES:
            parts.append(_node_text(n))
        elif n.type == "element":
            for child in n.children:
                walk(child)

    walk(node)
    return " ".join(" ".join(parts).split())


def _quoted_attr_value(open_tag: Node, attr_name: str) -> str | None:
    for child in open_tag.children:
        if child.type != "attribute":
            continue
        name_node = next((c for c in child.children if c.type == "attribute_name"), None)
        if name_node is None or _node_text(name_node).lower() != attr_name:
            continue
        quoted = next((c for c in child.children if c.type == "quoted_attribute_value"), None)
        if quoted is None:
            continue
        value = _node_text(quoted).strip()
        if value.startswith(('"', "'")) and value.endswith(value[0]):
            value = value[1:-1].strip()
        return value or None
    return None


class VueExtractor:
    """Extractor for Vue/Nuxt .vue Single File Components."""

    extensions: tuple[str, ...] = (".vue",)
    # Nuxt/Vite build outputs (node_modules and dist are shared with the JS layer).
    EXCLUDED_DIRS: frozenset[str] = frozenset({"node_modules", "dist", "build", ".output", ".nuxt"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"vue": 3}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        lines = text.splitlines()
        fname = Path(rel_path).name
        component_name = Path(rel_path).stem

        imports: list[str] = []
        symbols: list[ExtractedSymbol] = []
        ui_strings: list[ExtractedString] = []
        relations: list[ExtractedRelation] = []
        seen_starts: set[int] = set()
        macros: list[str] = []

        for m in _SCRIPT_BLOCK_RE.finditer(text):
            script_body = m.group(1)
            line_offset = text[: m.start(1)].count("\n")
            blk_imports, blk_syms, blk_routes = extract_js_blocks(
                rel_path,
                script_body,
                line_offset=line_offset,
                seen_starts=seen_starts,
            )
            imports.extend(blk_imports)
            symbols.extend(blk_syms)
            ui_strings.extend(blk_routes)
            for macro_m in _VUE_MACRO_RE.finditer(script_body):
                macro = macro_m.group(1)
                if macro not in macros:
                    macros.append(macro)
            for decl_m in _VUE_MACRO_DECL_RE.finditer(script_body):
                abs_line = line_offset + script_body[: decl_m.start()].count("\n") + 1
                if abs_line in seen_starts:
                    continue
                seen_starts.add(abs_line)
                macro_name = decl_m.group(2)
                var_name = decl_m.group(1) or macro_name
                sig = decl_m.group(0).strip()[:260]
                symbols.append(
                    ExtractedSymbol(
                        parent_name=component_name,
                        name=var_name,
                        symbol_type=f"vue_{macro_name.replace('define', '').lower()}",
                        signature=sig,
                        doc="",
                        body_preview=sig,
                        start_line=abs_line,
                        end_line=abs_line,
                        content_hash=sha256_text(sig),
                    )
                )

        child_components: list[str] = []
        routes: list[str] = [u.text for u in ui_strings if u.kind == "route"]
        labels: list[str] = []

        tpl_m = _TEMPLATE_BLOCK_RE.search(text)
        if tpl_m:
            tpl_body = tpl_m.group(1)
            tpl_offset = text[: tpl_m.start(1)].count("\n")
            tpl_tree = Parser(_TPL_LANGUAGE).parse(tpl_body.encode("utf-8"))

            seen_tags: set[str] = set()
            tpl_routes: list[ExtractedString] = []
            tpl_headings: list[ExtractedString] = []
            tpl_texts: list[ExtractedString] = []

            def visit(node: Node) -> None:
                node_type = node.type
                if node_type == "attribute":
                    name_node = next((c for c in node.children if c.type == "attribute_name"), None)
                    if name_node is not None and _node_text(name_node).lower() in _VUE_ROUTE_ATTRS:
                        quoted = next(
                            (c for c in node.children if c.type == "quoted_attribute_value"), None
                        )
                        if quoted is not None:
                            val = _node_text(quoted).strip()
                            if val.startswith(('"', "'")) and val.endswith(val[0]):
                                val = val[1:-1].strip()
                            if val and not val.startswith("#"):
                                tpl_routes.append(
                                    ExtractedString(
                                        line=tpl_offset + node.start_point.row + 1,
                                        kind="route",
                                        key="vue_link",
                                        text=val[:300],
                                    )
                                )
                    return
                if node_type == "element":
                    tag = _tag_of(node)
                    if (
                        _PASCAL_TAG_RE.fullmatch(tag)
                        and tag != component_name
                        and tag not in seen_tags
                    ):
                        seen_tags.add(tag)
                        child_components.append(tag)
                        relations.append(
                            ExtractedRelation(
                                source_class=component_name,
                                relation="uses_type",
                                target_type=tag,
                            )
                        )
                    if tag == "slot":
                        open_tag = _open_tag(node)
                        slot_name = (
                            _quoted_attr_value(open_tag, "name") if open_tag else None
                        ) or ("default")
                        line = tpl_offset + node.start_point.row + 1
                        tag_text = _node_text(open_tag) if open_tag is not None else ""
                        symbols.append(
                            ExtractedSymbol(
                                parent_name=component_name,
                                name=f"slot:{slot_name}",
                                symbol_type="vue_slot",
                                signature=f'<slot name="{slot_name}">',
                                doc="",
                                body_preview=tag_text[:400],
                                start_line=line,
                                end_line=line,
                                content_hash=sha256_text(tag_text),
                            )
                        )
                    if tag in _VUE_HEADING_TAGS:
                        val = _subtree_text(node)
                        if len(val) >= 3:
                            labels.append(val)
                            tpl_headings.append(
                                ExtractedString(
                                    line=tpl_offset + node.start_point.row + 1,
                                    kind="label",
                                    key="heading",
                                    text=val[:300],
                                )
                            )
                # Text runs: consecutive text/entity children (the historical
                # ``>([^<>]{4,180})<`` window). Pure ``{{ }}`` interpolations
                # are not labels.
                run_parts: list[Node] = []

                def flush_run() -> None:
                    if not run_parts:
                        return
                    first = run_parts[0]
                    val = " ".join(" ".join(_node_text(n) for n in run_parts).split())
                    run_parts.clear()
                    if len(val) >= 4 and not (val.startswith("{{") and val.endswith("}}")):
                        tpl_texts.append(
                            ExtractedString(
                                line=tpl_offset + first.start_point.row + 1,
                                kind="label",
                                key="ui",
                                text=val[:300],
                            )
                        )
                        if len(labels) < 25:
                            labels.append(val)

                for child in node.children:
                    if child.type in _TEXT_NODES:
                        run_parts.append(child)
                    else:
                        flush_run()
                        visit(child)
                flush_run()

            visit(tpl_tree.root_node)
            ui_strings.extend(tpl_routes)
            ui_strings.extend(tpl_headings)
            ui_strings.extend(tpl_texts)
            routes.extend(r.text for r in tpl_routes)

        unique_imports = sorted(set(imports))
        comp_body = (
            f"Vue SFC: {rel_path}\n"
            + (f"Imports: {', '.join(unique_imports[:15])}\n" if unique_imports else "")
            + (f"Macros: {', '.join(macros)}\n" if macros else "")
            + (f"Components: {', '.join(child_components[:20])}\n" if child_components else "")
            + (f"Routes: {', '.join(routes[:10])}\n" if routes else "")
            + (f"Labels: {', '.join(labels[:15])}" if labels else "")
        ).strip()

        comp_symbol = ExtractedSymbol(
            parent_name=fname,
            name=component_name,
            symbol_type="vue_component",
            signature=f"VueComponent {component_name}",
            doc="",
            body_preview=comp_body[:2000],
            start_line=1,
            end_line=max(1, len(lines)),
            content_hash=sha256_text(comp_body),
        )
        all_symbols = [comp_symbol, *symbols]
        skeleton = "\n".join(s.signature for s in all_symbols)[:1600]

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="vue",
            file_role=classify_file_role(rel_path),
            class_skeleton=skeleton,
            imports=unique_imports,
            relations=relations,
            symbols=all_symbols,
            ui_strings=ui_strings[:200],
        )
