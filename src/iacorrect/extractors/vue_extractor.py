"""Vue Single File Component (.vue) extractor for <script> and <template> blocks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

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
_SLOT_TAG_RE = re.compile(r'<slot\b(?:\s+[^>]*?\bname\s*=\s*["\']([^"\']+)["\'])?[^>]*>', re.I)
_PASCAL_TAG_RE = re.compile(r"<([A-Z][A-Za-z0-9_]*)(?:\s|>|/>)")
_ATTR_ROUTE_RE = re.compile(r'(?:\bto|\bhref|\baction)\s*=\s*["\']([^"\']+)["\']', re.I)
_HEADING_RE = re.compile(r"<(?:h1|h2|h3|title)\b[^>]*>(.*?)</(?:h1|h2|h3|title)>", re.DOTALL | re.I)
_TEXT_NODE_RE = re.compile(r">([^<>]{4,180})<")
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


class VueExtractor:
    """Extractor for Vue/Nuxt .vue Single File Components."""

    extensions = (".vue",)
    # Nuxt/Vite build outputs (node_modules and dist are shared with the JS layer).
    EXCLUDED_DIRS: frozenset[str] = frozenset({"node_modules", "dist", "build", ".output", ".nuxt"})
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"vue": 2}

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

            seen_tags: set[str] = set()
            for tag_m in _PASCAL_TAG_RE.finditer(tpl_body):
                tag = tag_m.group(1)
                if tag != component_name and tag not in seen_tags:
                    seen_tags.add(tag)
                    child_components.append(tag)
                    relations.append(
                        ExtractedRelation(
                            source_class=component_name,
                            relation="uses_type",
                            target_type=tag,
                        )
                    )

            for s_m in _SLOT_TAG_RE.finditer(tpl_body):
                slot_name = s_m.group(1) or "default"
                line = tpl_offset + tpl_body[: s_m.start()].count("\n") + 1
                symbols.append(
                    ExtractedSymbol(
                        parent_name=component_name,
                        name=f"slot:{slot_name}",
                        symbol_type="vue_slot",
                        signature=f'<slot name="{slot_name}">',
                        doc="",
                        body_preview=s_m.group(0)[:400],
                        start_line=line,
                        end_line=line,
                        content_hash=sha256_text(s_m.group(0)),
                    )
                )

            for r_m in _ATTR_ROUTE_RE.finditer(tpl_body):
                val = r_m.group(1).strip()
                if val and not val.startswith("#"):
                    line = tpl_offset + tpl_body[: r_m.start()].count("\n") + 1
                    routes.append(val)
                    ui_strings.append(
                        ExtractedString(line=line, kind="route", key="vue_link", text=val[:300])
                    )

            for h_m in _HEADING_RE.finditer(tpl_body):
                val = " ".join(_TAG_STRIP_RE.sub(" ", h_m.group(1)).split())
                if len(val) >= 3:
                    line = tpl_offset + tpl_body[: h_m.start()].count("\n") + 1
                    labels.append(val)
                    ui_strings.append(
                        ExtractedString(line=line, kind="label", key="heading", text=val[:300])
                    )

            for t_m in _TEXT_NODE_RE.finditer(tpl_body):
                val = " ".join(t_m.group(1).split())
                if len(val) >= 4 and not (val.startswith("{{") and val.endswith("}}")):
                    line = tpl_offset + tpl_body[: t_m.start()].count("\n") + 1
                    if len(labels) < 25:
                        labels.append(val)
                    ui_strings.append(
                        ExtractedString(line=line, kind="label", key="ui", text=val[:300])
                    )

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
