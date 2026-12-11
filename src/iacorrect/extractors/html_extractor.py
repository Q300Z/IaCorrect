"""HTML / XHTML extractor stripping style/script/comments before collecting labels and routes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

from iacorrect.extractors.base import (
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    sha256_text,
)

_STRIP_NOISE_RE = re.compile(
    r"<!--.*?-->|<style\b[^>]*>.*?</style>|<script\b[^>]*>.*?</script>",
    re.DOTALL | re.I,
)
_ACTION_RE = re.compile(r'(?:action|href)\s*=\s*["\']([^"\']+)["\']', re.I)
_TITLE_RE = re.compile(r"<(?:title|h1|h2)\b[^>]*>(.*?)</(?:title|h1|h2)>", re.DOTALL | re.I)
_TEXT_RE = re.compile(r">([^<>]{4,180})<")
_TAG_RE = re.compile(r"<[^>]+>")


class HtmlExtractor:
    extensions = (".html", ".htm", ".xhtml")
    EXCLUDED_DIRS: frozenset[str] = frozenset()
    EXCLUDED_EXTENSIONS: frozenset[str] = frozenset()
    #: Current output version per produced language. Bump the entry of a
    #: language whose OUTPUT changed so only that language is re-extracted.
    OUTPUT_VERSIONS: ClassVar[dict[str, int]] = {"html": 2}

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction:
        cleaned = _STRIP_NOISE_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
        ui_strings: list[ExtractedString] = []
        fname = Path(rel_path).name

        routes: list[str] = []
        for m in _ACTION_RE.finditer(cleaned):
            val = m.group(1).strip()
            if val and not val.startswith("#"):
                line = cleaned[: m.start()].count("\n") + 1
                routes.append(val)
                ui_strings.append(
                    ExtractedString(line=line, kind="route", key="action", text=val[:300])
                )

        labels: list[str] = []
        for m in _TITLE_RE.finditer(cleaned):
            val = " ".join(_TAG_RE.sub(" ", m.group(1)).split())
            if len(val) >= 3:
                line = cleaned[: m.start()].count("\n") + 1
                labels.append(val)
                ui_strings.append(
                    ExtractedString(line=line, kind="label", key="heading", text=val[:300])
                )

        for m in _TEXT_RE.finditer(cleaned):
            val = " ".join(m.group(1).split())
            if len(val) >= 4:
                line = cleaned[: m.start()].count("\n") + 1
                if len(labels) < 25:
                    labels.append(val)
                ui_strings.append(
                    ExtractedString(line=line, kind="label", key="ui", text=val[:300])
                )

        visible = " ".join(_TAG_RE.sub(" ", cleaned).split())[:1400]
        summary_body = (
            f"HTML: {rel_path}\n"
            + (f"Routes: {', '.join(routes[:10])}\n" if routes else "")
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
            symbols=[sym],
            ui_strings=ui_strings[:200],
        )
