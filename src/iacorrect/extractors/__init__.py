"""Modular extractor registry dispatching by file extension."""

from __future__ import annotations

from pathlib import Path

from iacorrect.extractors.base import (
    BASE_EXCLUDED_DIRS,
    BASE_EXCLUDED_EXTENSIONS,
    EXTRACTOR_VERSION,
    ExtractedRelation,
    ExtractedString,
    ExtractedSymbol,
    FileExtraction,
    FileExtractor,
    classify_file_role,
    read_text_robust,
    sha256_text,
)
from iacorrect.extractors.cpp_extractor import CppExtractor
from iacorrect.extractors.csharp_extractor import CSharpExtractor
from iacorrect.extractors.css_extractor import CssExtractor
from iacorrect.extractors.dart_extractor import DartExtractor
from iacorrect.extractors.elixir_extractor import ElixirExtractor
from iacorrect.extractors.go_extractor import GoExtractor
from iacorrect.extractors.html_extractor import HtmlExtractor
from iacorrect.extractors.java_extractor import JavaExtractor
from iacorrect.extractors.js_extractor import JsExtractor
from iacorrect.extractors.jsp_extractor import JspExtractor
from iacorrect.extractors.kotlin_extractor import KotlinExtractor
from iacorrect.extractors.objc_extractor import ObjCExtractor
from iacorrect.extractors.prisma_extractor import PrismaExtractor
from iacorrect.extractors.python_extractor import PythonExtractor
from iacorrect.extractors.rust_extractor import RustExtractor
from iacorrect.extractors.sql_extractor import SqlExtractor
from iacorrect.extractors.swift_extractor import SwiftExtractor
from iacorrect.extractors.text_extractors import (
    GenericTextExtractor,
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
    RustExtractor(),
    GoExtractor(),
    CSharpExtractor(),
    ElixirExtractor(),
    CppExtractor(),
    CssExtractor(),
    DartExtractor(),
    KotlinExtractor(),
    SwiftExtractor(),
    ObjCExtractor(),
    PrismaExtractor(),
    MarkdownExtractor(),
    PropertiesExtractor(),
    TextConfigExtractor(),
    GenericTextExtractor(),
)

_TEXT_CONFIG_EXTRACTOR = TextConfigExtractor()
#: Repli texte brut (lot F — corpus « tout format ») : jamais dispatché par
#: extension, seulement via ``get_extractor(..., allow_generic_text=True)``.
_GENERIC_TEXT_EXTRACTOR = GenericTextExtractor()

REGISTRY: dict[str, FileExtractor] = {
    ext: extractor for extractor in _EXTRACTORS for ext in extractor.extensions
}


def supported_extensions() -> tuple[str, ...]:
    """Return all supported file extensions."""
    return tuple(REGISTRY.keys())


#: Effective default exclusion sets — aggregated ONCE at import time ("compile
#: time" for a pure-Python package): tooling layer + every extractor's declared
#: artifacts. Direct attribute access (no getattr fallback): an extractor
#: missing its EXCLUDED_DIRS / EXCLUDED_EXTENSIONS declaration raises
#: AttributeError here, at startup — a forgotten declaration can never silently
#: drop a language's build artifacts from indexing.
DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(BASE_EXCLUDED_DIRS)
DEFAULT_EXCLUDED_EXTENSIONS: frozenset[str] = frozenset(BASE_EXCLUDED_EXTENSIONS)
for _extractor in _EXTRACTORS:
    DEFAULT_EXCLUDED_DIRS = DEFAULT_EXCLUDED_DIRS | _extractor.EXCLUDED_DIRS
    DEFAULT_EXCLUDED_EXTENSIONS = DEFAULT_EXCLUDED_EXTENSIONS | _extractor.EXCLUDED_EXTENSIONS
del _extractor

#: Effective per-language output versions — aggregated ONCE at import time from
#: every extractor's ``OUTPUT_VERSIONS`` declaration. Direct attribute access
#: (no getattr fallback): an extractor missing the declaration raises
#: AttributeError here, at startup — like the exclusion sets above, a forgotten
#: declaration can never silently pass. Two extractors declaring conflicting
#: versions for the same language is a bug and raises too.
LANGUAGE_VERSIONS: dict[str, int] = {}
for _extractor in _EXTRACTORS:
    for _lang, _ver in _extractor.OUTPUT_VERSIONS.items():
        _known = LANGUAGE_VERSIONS.get(_lang)
        if _known is not None and _known != _ver:
            raise RuntimeError(
                f"Conflicting OUTPUT_VERSIONS for language '{_lang}': {_known} vs {_ver}"
            )
        LANGUAGE_VERSIONS[_lang] = _ver
del _extractor, _lang, _ver


def expected_version_for(language: str | None) -> int:
    """Output version a file of ``language`` is expected to carry.

    Returns the language's declared ``OUTPUT_VERSIONS`` entry when known,
    floored at the global ``EXTRACTOR_VERSION`` baseline: bumping
    ``EXTRACTOR_VERSION`` re-extracts every language (global safety net), while
    bumping a single language's entry above the baseline re-extracts only that
    language (incremental migration). Unknown or NULL languages fall back to
    ``EXTRACTOR_VERSION``.
    """
    if language is None:
        return EXTRACTOR_VERSION
    declared = LANGUAGE_VERSIONS.get(language)
    if declared is None:
        return EXTRACTOR_VERSION
    return max(declared, EXTRACTOR_VERSION)


def default_excluded_dirs() -> frozenset[str]:
    """Tooling-level + per-language default excluded directories (aggregated at import).

    Each extractor declares its own language-specific build artifacts via the
    ``EXCLUDED_DIRS`` contract attribute; the tooling layer (VCS, editors,
    caches) contributes ``BASE_EXCLUDED_DIRS``. User config only ever adds on
    top of this set.
    """
    return DEFAULT_EXCLUDED_DIRS


def default_excluded_extensions() -> frozenset[str]:
    """Tooling-level + per-language default excluded extensions (aggregated at import)."""
    return DEFAULT_EXCLUDED_EXTENSIONS


def get_extractor(rel_path: str, allow_generic_text: bool = False) -> FileExtractor | None:
    """Return matching extractor for a relative file path.

    ``allow_generic_text`` active le repli texte brut (lot F — corpus
    documentaires de **n'importe quel format**) : un fichier sans extension
    connue est alors extrait en texte simple au lieu d'être ignoré. Désactivé
    par défaut — l'indexation d'un projet de code reste stricte.
    """
    low = rel_path.lower()
    if Path(low).name in ("makefile", "gnumakefile"):
        return _TEXT_CONFIG_EXTRACTOR
    for ext, extractor in REGISTRY.items():
        if low.endswith(ext):
            return extractor
    if allow_generic_text:
        return _GENERIC_TEXT_EXTRACTOR
    return None


def extract_file(
    repo_dir: Path, rel_path: str, allow_generic_text: bool = False
) -> FileExtraction | None:
    """Parse a repository file using the registered language extractor."""
    extractor = get_extractor(rel_path, allow_generic_text=allow_generic_text)
    if extractor is None:
        return None
    full_path = repo_dir / rel_path
    if not full_path.is_file():
        return None
    text = read_text_robust(full_path)
    content_hash = sha256_text(text)
    return extractor.extract(rel_path, text, content_hash)


__all__ = [
    "DEFAULT_EXCLUDED_DIRS",
    "DEFAULT_EXCLUDED_EXTENSIONS",
    "EXTRACTOR_VERSION",
    "LANGUAGE_VERSIONS",
    "REGISTRY",
    "ExtractedRelation",
    "ExtractedString",
    "ExtractedSymbol",
    "FileExtraction",
    "FileExtractor",
    "classify_file_role",
    "expected_version_for",
    "extract_file",
    "get_extractor",
    "read_text_robust",
    "sha256_text",
    "supported_extensions",
]
