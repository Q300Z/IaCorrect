"""Markdown and .properties extractors."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import tree_sitter_markdown
from tree_sitter import Language, Node, Parser

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

#: Block-level markdown grammar (tree-sitter-markdown 0.5.x).
_MD_LANGUAGE = Language(tree_sitter_markdown.language())

#: Subtrees that never yield a heading under the historical line-based rule
#: (a ``>`` prefix fails ``startswith("#")``; fenced/indented code lines were
#: only ever headings by accident — excluding them removes false positives).
_MD_HEADING_BLOCKLIST = frozenset(
    {"block_quote", "fenced_code_block", "indented_code_block", "inline"}
)


def _collect_headings(node: Node, out: list[Node]) -> None:
    """ATX headings outside blockquotes and code blocks, in document order."""
    if node.type in _MD_HEADING_BLOCKLIST:
        return
    if node.type == "atx_heading":
        out.append(node)
        return
    for child in node.children:
        _collect_headings(child, out)


class MarkdownExtractor:
    extensions: tuple[str, ...] = (".md",)
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"markdown": 3}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        lines = text.splitlines()
        fname = Path(rel_path).name

        heading_nodes: list[Node] = []
        tree = Parser(_MD_LANGUAGE).parse(text.encode("utf-8"))
        _collect_headings(tree.root_node, heading_nodes)

        sections: list[tuple[str, int, int, list[str]]] = []
        cur_title = fname
        if not heading_nodes:
            if lines:
                sections.append((cur_title, 1, len(lines), lines))
        else:
            # Preamble before the first heading keeps the filename as title.
            first_line = heading_nodes[0].start_point.row + 1
            if first_line > 1:
                sections.append((cur_title, 1, first_line - 1, lines[: first_line - 1]))
            for idx, node in enumerate(heading_nodes):
                start_l = node.start_point.row + 1
                raw = (node.text or b"").decode("utf-8", "replace")
                title = raw.lstrip().lstrip("#").strip() or cur_title
                cur_title = title
                end_l = (
                    heading_nodes[idx + 1].start_point.row
                    if idx + 1 < len(heading_nodes)
                    else len(lines)
                )
                sections.append((title, start_l, end_l, lines[start_l - 1 : end_l]))

        symbols = []
        for title, start_l, end_l, buf in sections:
            body = "\n".join(buf).strip()
            if not body:
                continue
            symbols.append(
                ExtractedSymbol(
                    parent_name=rel_path,
                    name=title[:120],
                    symbol_type="doc_section",
                    signature=title[:200],
                    doc="",
                    body_preview=body[:2000],
                    start_line=start_l,
                    end_line=end_l,
                    content_hash=sha256_text(f"{title}\n{body}"),
                )
            )

        # File-level FTS content: the section titles form a lexical skeleton so the
        # fts_file channel (bm25 weight 0.6) can match a doc directly, instead of
        # only via its individual doc_section symbols. Also used as the doc-summary
        # prompt outline; analyzer/workspace reads are benign.
        skeleton = "\n".join(title for title, _, _, _ in sections)[:1600]

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="markdown",
            file_role="doc",
            class_skeleton=skeleton,
            symbols=symbols,
        )


class TextConfigExtractor:
    """Generic extractor for config, build, shell, and plain-text files."""

    extensions: tuple[str, ...] = (".toml", ".yaml", ".yml", ".sh", ".gradle", ".kts", ".txt")
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"shell": 2, "config": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        fname = Path(rel_path).name
        low = fname.lower()
        lines = text.splitlines()
        role = "doc" if low.endswith(".txt") else "config"
        lang = "shell" if low.endswith(".sh") or low in ("makefile", "gnumakefile") else "config"
        preview = "\n".join(lines[:120])[:2000]
        sym = ExtractedSymbol(
            parent_name=fname,
            name=fname,
            symbol_type="config_file",
            signature=f"{lang}: {fname}",
            doc="",
            body_preview=preview,
            start_line=1,
            end_line=max(1, min(len(lines), 120)),
            content_hash=sha256_text(preview),
        )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language=lang,
            file_role=role,
            class_skeleton=sym.signature,
            symbols=[sym],
        )


class PropertiesExtractor:
    extensions: tuple[str, ...] = (".properties",)
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"properties": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        ui_strings: list[ExtractedString] = []
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            start_idx = i + 1
            s = lines[i].strip()
            if not s or s.startswith("#") or s.startswith("!"):
                i += 1
                continue
            while s.endswith("\\") and i + 1 < len(lines):
                i += 1
                s = s[:-1] + lines[i].strip()
            sep_idx = -1
            for ch in ("=", ":"):
                pos = s.find(ch)
                if pos != -1 and (sep_idx == -1 or pos < sep_idx):
                    sep_idx = pos
            if sep_idx > 0:
                k = s[:sep_idx].strip()
                v = s[sep_idx + 1 :].strip()
                if k and v:
                    ui_strings.append(
                        ExtractedString(line=start_idx, kind="i18n", key=k, text=v[:300])
                    )
            i += 1

        fname = Path(rel_path).name
        symbols = []
        if ui_strings:
            preview = "\n".join(f"{u.key}={u.text}" for u in ui_strings[:40])[:2000]
            symbols.append(
                ExtractedSymbol(
                    parent_name=fname,
                    name=fname,
                    symbol_type="properties_file",
                    signature=f"Properties {fname}",
                    doc="",
                    body_preview=preview,
                    start_line=1,
                    end_line=max(1, len(lines)),
                    content_hash=sha256_text(preview),
                )
            )

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="properties",
            file_role="config",
            class_skeleton="\n".join(f"{u.key}={u.text}" for u in ui_strings[:25])[:1600],
            symbols=symbols,
            ui_strings=ui_strings,
        )
