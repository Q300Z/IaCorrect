"""HTML / XHTML extractor driven by the tree-sitter-html grammar.

Structural walk of the parse tree replaces the noise-stripping regex pass:
comments, ``<script>``/``<style>`` raw text and doctype nodes are separate
grammar nodes and are never harvested. Labels come from ``text``/``entity``
runs inside elements; routes from ``action``/``href`` quoted attribute values.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import tree_sitter_html
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

_HTML_LANGUAGE = Language(tree_sitter_html.language())

#: Elements whose text content is indexed as a page heading label.
_HEADING_TAGS = frozenset({"title", "h1", "h2"})
#: Attributes whose quoted value is an actionable route.
_ROUTE_ATTRS = frozenset({"action", "href"})
#: Node types that contribute visible text (``entity`` covers ``&amp;`` etc.).
_TEXT_NODES = frozenset({"text", "entity"})


def _tag_name(element: Node) -> str:
    start_tag = next((c for c in element.children if c.type == "start_tag"), None)
    if start_tag is None:
        return ""
    name = next((c for c in start_tag.children if c.type == "tag_name"), None)
    return (name.text or b"").decode("utf-8", "replace").lower() if name else ""


def _node_text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "replace")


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


class HtmlExtractor:
    extensions: tuple[str, ...] = (".html", ".htm", ".xhtml")
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"html": 3}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        fname = Path(rel_path).name
        parser = Parser(_HTML_LANGUAGE)
        tree = parser.parse(text.encode("utf-8"))

        routes: list[ExtractedString] = []
        headings: list[ExtractedString] = []
        texts: list[ExtractedString] = []
        labels: list[str] = []

        def visit(node: Node) -> None:
            node_type = node.type
            if node_type == "attribute":
                name_node = next((c for c in node.children if c.type == "attribute_name"), None)
                if name_node is not None and _node_text(name_node).lower() in _ROUTE_ATTRS:
                    quoted = next(
                        (c for c in node.children if c.type == "quoted_attribute_value"), None
                    )
                    if quoted is not None:
                        value = _node_text(quoted).strip()
                        if value.startswith(('"', "'")) and value.endswith(value[0]):
                            value = value[1:-1].strip()
                        if value and not value.startswith("#"):
                            routes.append(
                                ExtractedString(
                                    line=node.start_point.row + 1,
                                    kind="route",
                                    key="action",
                                    text=value[:300],
                                )
                            )
                return
            if node_type == "element" and _tag_name(node) in _HEADING_TAGS:
                heading = _subtree_text(node)
                if len(heading) >= 3:
                    headings.append(
                        ExtractedString(
                            line=node.start_point.row + 1,
                            kind="label",
                            key="heading",
                            text=heading[:300],
                        )
                    )
                    if len(labels) < 25:
                        labels.append(heading)
            # Text runs: consecutive text/entity children (the historical
            # ``>([^<>]{4,180})<`` window). ``script_element``/``style_element``
            # hold ``raw_text`` and comments are separate nodes, so embedded
            # code never leaks into labels.
            run_parts: list[Node] = []

            def flush_run() -> None:
                if not run_parts:
                    return
                first = run_parts[0]
                run = " ".join(" ".join(_node_text(n) for n in run_parts).split())
                run_parts.clear()
                if len(run) >= 4:
                    texts.append(
                        ExtractedString(
                            line=first.start_point.row + 1,
                            kind="label",
                            key="ui",
                            text=run[:300],
                        )
                    )
                    if len(labels) < 25:
                        labels.append(run)

            for child in node.children:
                if child.type in _TEXT_NODES:
                    run_parts.append(child)
                else:
                    flush_run()
                    visit(child)
            flush_run()

        visit(tree.root_node)

        visible = _subtree_text(tree.root_node)[:1400]
        ui_strings = routes + headings + texts
        summary_body = (
            f"HTML: {rel_path}\n"
            + (f"Routes: {', '.join(r.text for r in routes[:10])}\n" if routes else "")
            + (f"Labels: {', '.join(labels[:15])}\n" if labels else "")
            + f"Text: {visible}"
        )
        sym = ExtractedSymbol(
            parent_name=fname,
            name=fname,
            symbol_type="html_page",
            signature=f"HTML {fname}",
            doc="",
            body_preview=summary_body[:2000],
            start_line=1,
            end_line=max(1, len(text.splitlines())),
            content_hash=sha256_text(summary_body),
        )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="html",
            file_role="code",
            class_skeleton=summary_body[:1600],
            imports=[],
            symbols=[sym],
            ui_strings=ui_strings[:200],
        )
