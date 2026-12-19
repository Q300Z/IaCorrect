"""Markdown, .properties and generic-text extractors."""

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
from iacorrect.frontmatter import parse_frontmatter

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


def split_chunked(
    lines: list[str], max_chars: int
) -> list[tuple[int, int, str]]:
    """Découpe des lignes en chunks d'au plus ``max_chars`` caractères (Lot F4).

    Le découpage préfère les frontières de paragraphe (lignes vides) ; un
    paragraphe surdimensionné est découpé à la dure (au caractère, en
    préférant une frontière d'espace). Retourne des tuples
    ``(début, fin, texte)`` avec des offsets de **lignes relatifs au
    début de la section** (bornes incluses), pour préserver la
    provenance ligne par ligne.

    Partagé par ``MarkdownExtractor`` (sections longues) et
    ``GenericTextExtractor`` (fichiers sans format connu — corpus
    documentaires « tout format », lot F).
    """
    body = "\n".join(lines).strip()
    if not body:
        return []
    if len(body) <= max_chars:
        return [(0, len(lines) - 1, body)]

    # Paragraphes = lignes non vides consécutives.
    paras: list[tuple[int, int, str]] = []
    start: int | None = None
    buf: list[str] = []
    for i, line in enumerate(lines):
        if line.strip():
            if start is None:
                start = i
            buf.append(line)
        elif buf:
            paras.append((start if start is not None else 0, i - 1, "\n".join(buf)))
            start = None
            buf = []
    if buf:
        paras.append((start if start is not None else 0, len(lines) - 1, "\n".join(buf)))

    chunks: list[tuple[int, int, str]] = []
    cur: list[tuple[int, int, str]] = []
    cur_len = 0

    def flush() -> None:
        nonlocal cur, cur_len
        if cur:
            chunks.append((cur[0][0], cur[-1][1], "\n\n".join(p[2] for p in cur)))
            cur = []
            cur_len = 0

    for p_start, p_end, p_text in paras:
        if len(p_text) > max_chars:
            # Paragraphe surdimensionné : découpe à la dure.
            flush()
            pos = 0
            span = max(1, p_end - p_start + 1)
            while pos < len(p_text):
                end = min(pos + max_chars, len(p_text))
                piece = p_text[pos:end]
                if end < len(p_text):
                    cut = piece.rfind(" ")
                    if cut > max_chars // 2:
                        piece = piece[:cut]
                        end = pos + len(piece)
                # Offsets de lignes : approximation proportionnelle dans
                # le paragraphe (le découpe dure n'a pas de frontière de
                # ligne fiable).
                o_start = p_start + int(pos / len(p_text) * span)
                o_end = min(p_end, p_start + int(end / len(p_text) * span))
                chunks.append((o_start, max(o_start, o_end), piece))
                pos = end
            continue
        add = len(p_text) + (2 if cur else 0)
        if cur_len + add > max_chars:
            flush()
            add = len(p_text)
        cur.append((p_start, p_end, p_text))
        cur_len += add
    flush()
    return chunks


class MarkdownExtractor:
    extensions: tuple[str, ...] = (".md",)
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    #: v4 (lot F1) : frontmatter YAML extrait du corps, enrichit le squelette.
    #: v5 (lot F4) : sections longues découpées en chunks <= MAX_CHUNK_CHARS.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"markdown": 5}

    #: Lot F4 : taille max d'un chunk documentaire (caractères), alignée sur
    #: la coupe historique de ``body_preview`` (2 000) — une section longue
    #: n'est plus tronquée mais découpée, pour que les corpus de milliers de
    #: pages restent entièrement indexés (FTS + embeddings par chunk).
    MAX_CHUNK_CHARS: ClassVar[int] = 2000

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        # Lot F1 : extraire le frontmatter YAML (title/source/description...)
        # avant l'analyse tree-sitter. Les lignes de l'en-tête sont vidées
        # (remplacées par des lignes vides) plutôt que supprimées, pour que
        # start_line/end_line des sections restent alignés sur le fichier
        # d'origine. Le frontmatter ne pollue plus la première section.
        meta, body = parse_frontmatter(text)
        if meta:
            front_lines = text[: len(text) - len(body)].count("\n")
            text = "\n" * front_lines + body
        lines = text.splitlines()
        fname = Path(rel_path).name

        heading_nodes: list[Node] = []
        tree = Parser(_MD_LANGUAGE).parse(text.encode("utf-8"))
        _collect_headings(tree.root_node, heading_nodes)

        sections: list[tuple[str, int, int, list[str]]] = []
        cur_title = fname
        if not heading_nodes:
            if lines:
                # Lot F1 : sans titre ATX, le `title` du frontmatter (s'il
                # existe) fait office de titre de la page entière.
                cur_title = meta.get("title") or fname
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
        for title, start_l, _end_l, buf in sections:
            # Lot F4 : une longue section est découpée en chunks d'au plus
            # MAX_CHUNK_CHARS caractères (frontières de paragraphe préférées)
            # — plus aucun contenu perdu dans body_preview (coupe historique
            # 2 000). Un chunk = un symbole doc_section, avec son propre
            # content_hash : la réutilisation d'embeddings par hash du
            # pipeline s'applique chunk par chunk.
            chunks = self._split_chunked(buf, self.MAX_CHUNK_CHARS)
            total = len(chunks)
            for idx, (off_start, off_end, chunk_text) in enumerate(chunks, 1):
                name = title if total == 1 else f"{title} ({idx}/{total})"
                symbols.append(
                    ExtractedSymbol(
                        parent_name=rel_path,
                        name=name[:120],
                        symbol_type="doc_section",
                        signature=title[:200],
                        doc="",
                        body_preview=chunk_text,
                        start_line=start_l + off_start,
                        end_line=start_l + off_end,
                        content_hash=sha256_text(f"{title}\n{chunk_text}"),
                    )
                )

        # File-level FTS content: the section titles form a lexical skeleton so the
        # fts_file channel (bm25 weight 0.6) can match a doc directly, instead of
        # only via its individual doc_section symbols. Also used as the doc-summary
        # prompt outline; analyzer/workspace reads are benign.
        # Lot F1 : le frontmatter (title/description/source) enrichit le
        # squelette — ces métadonnées deviennent matchables directement.
        meta_lines = [
            f"{key}: {meta[key]}" for key in ("title", "description", "source") if meta.get(key)
        ]
        skeleton = "\n".join(meta_lines + [title for title, _, _, _ in sections])[:1600]

        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="markdown",
            file_role="doc",
            class_skeleton=skeleton,
            symbols=symbols,
            frontmatter=meta,
        )

    @staticmethod
    def _split_chunked(
        lines: list[str], max_chars: int
    ) -> list[tuple[int, int, str]]:
        """Délègue à :func:`split_chunked` (partagé avec GenericTextExtractor)."""
        return split_chunked(lines, max_chars)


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


class GenericTextExtractor:
    """Repli « texte brut » : tout fichier sans extracteur dédié (lot F — corpus).

    Activé **uniquement** quand l'appelant l'autorise explicitement
    (``allow_generic_text`` — indexation des corpus documentaires, qui peuvent
    avoir n'importe quelle structure : projet de code, ``.rst``/``.adoc``,
    ``Dockerfile``, fichiers sans extension…). L'indexation d'un projet de code
    reste stricte (extensions connues uniquement) : ce repli garantit qu'aucun
    format inattendu n'est silencieusement ignoré dans un corpus.
    """

    #: Jamais dispatché par extension : le repli est explicite (voir
    #: ``get_extractor(..., allow_generic_text=True)``).
    extensions: tuple[str, ...] = ()
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Nouveau repli (lot F) : pas d'historique à migrer, version = baseline.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"text": 2}

    #: Même coupe que ``MarkdownExtractor`` : un fichier long est découpé en
    #: chunks entièrement indexés (FTS + embeddings par chunk).
    MAX_CHUNK_CHARS: ClassVar[int] = 2000

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        fname = Path(rel_path).name
        lines = text.splitlines()
        chunks = split_chunked(lines, self.MAX_CHUNK_CHARS)
        total = len(chunks)
        symbols: list[ExtractedSymbol] = []
        for idx, (off_start, off_end, chunk_text) in enumerate(chunks, 1):
            name = fname if total == 1 else f"{fname} ({idx}/{total})"
            symbols.append(
                ExtractedSymbol(
                    parent_name=rel_path,
                    name=name[:120],
                    symbol_type="doc_section",
                    signature=f"text: {fname}",
                    doc="",
                    body_preview=chunk_text,
                    start_line=off_start + 1,
                    end_line=off_end + 1,
                    content_hash=sha256_text(chunk_text),
                )
            )
        return FileExtraction(
            path=rel_path,
            content_hash=content_hash,
            language="text",
            # Un corpus est de la documentation quel que soit son format :
            # le repli est toujours documentaire.
            file_role="doc",
            # Squelette lexical (canal fts_files) : début du fichier — un
            # format inconnu doit rester matchable directement.
            class_skeleton=text[:1600],
            symbols=symbols,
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
