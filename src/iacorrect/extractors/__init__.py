"""Modular extractor registry dispatching by file extension."""

from __future__ import annotations

from pathlib import Path

from iacorrect.extractors.base import (
    BASE_EXCLUDED_DIRS,
    BASE_EXCLUDED_EXTENSIONS,
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    FileExtractor,
    classify_file_role,
    read_text_robust,
    sha256_text,
)
from iacorrect.extractors.html_extractor import HtmlExtractor
from iacorrect.extractors.java_extractor import JavaExtractor
from iacorrect.extractors.js_extractor import JsExtractor
from iacorrect.extractors.jsp_extractor import JspExtractor
from iacorrect.extractors.python_extractor import PythonExtractor
from iacorrect.extractors.sql_extractor import SqlExtractor
from iacorrect.extractors.text_extractors import (
    MarkdownExtractor,
    PropertiesExtractor,
    TextConfigExtractor,
)
from iacorrect.extractors.vue_extractor import VueExtractor
from iacorrect.extractors.xml_extractor import XmlExtractor

_EXTRACTORS: tuple[FileExtractor, ...] = (
    JavaExtractor(),
    JspExtractor(),
    XmlExtractor(),
    SqlExtractor(),
    HtmlExtractor(),
    JsExtractor(),
    VueExtractor(),
    PythonExtractor(),
    MarkdownExtractor(),
    PropertiesExtractor(),
    TextConfigExtractor(),
)

_TEXT_CONFIG_EXTRACTOR = TextConfigExtractor()

REGISTRY: dict[str, FileExtractor] = {
    ext: extractor for extractor in _EXTRACTORS for ext in extractor.extensions
}


def supported_extensions() -> tuple[str, ...]:
    """Return all supported file extensions."""
    return tuple(REGISTRY.keys())


def default_excluded_dirs() -> frozenset[str]:
    """Union of tooling-level and per-language default excluded directories.

    Each extractor may own language-specific build artifacts via its
    ``EXCLUDED_DIRS`` class attribute; the tooling layer (VCS, editors, caches)
    contributes ``BASE_EXCLUDED_DIRS``. User config only ever adds on top.
    """
    dirs = set(BASE_EXCLUDED_DIRS)
    for extractor in _EXTRACTORS:
        dirs |= set(getattr(extractor, "EXCLUDED_DIRS", frozenset()))
    return frozenset(dirs)


def default_excluded_extensions() -> frozenset[str]:
    """Union of tooling-level and per-language default excluded extensions."""
    exts = set(BASE_EXCLUDED_EXTENSIONS)
    for extractor in _EXTRACTORS:
        exts |= set(getattr(extractor, "EXCLUDED_EXTENSIONS", frozenset()))
    return frozenset(exts)


def get_extractor(rel_path: str) -> FileExtractor | None:
    """Return matching extractor for a relative file path."""
    low = rel_path.lower()
    if Path(low).name in ("makefile", "gnumakefile"):
        return _TEXT_CONFIG_EXTRACTOR
    for ext, extractor in REGISTRY.items():
        if low.endswith(ext):
            return extractor
    return None


def extract_file(repo_dir: Path, rel_path: str) -> FileExtraction | None:
    """Parse a repository file using the registered language extractor."""
    extractor = get_extractor(rel_path)
    if extractor is None:
        return None
    full_path = repo_dir / rel_path
    if not full_path.is_file():
        return None
    text = read_text_robust(full_path)
    content_hash = sha256_text(text)
    return extractor.extract(rel_path, text, content_hash)


__all__ = [
    "REGISTRY",
    "ExtractedRelation",
    "ExtractedString",
    "ExtractedSymbol",
    "FileExtraction",
    "FileExtractor",
    "classify_file_role",
    "extract_file",
    "get_extractor",
    "read_text_robust",
    "sha256_text",
    "supported_extensions",
]
