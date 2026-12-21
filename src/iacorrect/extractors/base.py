"""Base models, protocol, and shared file helpers for modular extractors."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol

#: Global FALLBACK version for extractor output. Bump this whenever the OUTPUT
#: of EVERY language changes, or as a safety net; per-language output versions
#: are declared by each extractor via its ``OUTPUT_VERSIONS`` mapping and
#: aggregated by extractors/__init__.py into ``LANGUAGE_VERSIONS``. The indexer
#: resolves the expected version of a file with
#: ``expected_version_for(language)`` (per-language version when known, this
#: baseline otherwise) and stores it per file in files.extractor_version; rows
#: holding an older (or NULL) version are treated as stale and re-extracted in
#: place on the next incremental run. This makes a bump for one language
#: incremental: only that language's files are re-extracted, the rest keep their
#: current rows (summaries, vectors and co-change history untouched).
EXTRACTOR_VERSION = 2

# Exclusions owned by the tooling layer (VCS, editors, tool caches, binary assets).
# Language-specific build artifacts are DECLARED in each extractor via the
# EXCLUDED_DIRS / EXCLUDED_EXTENSIONS contract (see FileExtractor below); the
# effective sets are aggregated ONCE at import time by extractors/__init__.py
# (DEFAULT_EXCLUDED_DIRS / DEFAULT_EXCLUDED_EXTENSIONS, fail-fast: an extractor
# missing a declaration raises AttributeError at startup, never silently).
BASE_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".svn",
        ".iacorrect",
        ".cache",
        "output",
        "bin",
        "coverage",
        "vendor",
        "third_party",
        "third-party",
        ".idea",
        ".vscode",
    }
)
BASE_EXCLUDED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".svg",
        ".pdf",
        ".zip",
        ".gz",
        ".tar",
        ".bin",
        ".exe",
    }
)


@dataclass
class ExtractedSymbol:
    parent_name: str
    name: str
    symbol_type: str
    signature: str
    doc: str
    body_preview: str
    start_line: int
    end_line: int
    content_hash: str


@dataclass
class ExtractedString:
    line: int
    kind: str  # 'route', 'error', 'literal', 'i18n', 'config', 'sql', 'label', 'include'
    key: str
    text: str


@dataclass
class ExtractedRelation:
    source_class: str
    relation: str  # 'extends', 'implements', 'uses_type', 'calls'
    target_type: str
    #: Fully qualified name of ``target_type`` when the extractor can resolve
    #: it (Java ``calls``: explicit import > same-package visibility). Empty
    #: string otherwise; the graph channel then falls back to the simple name.
    target_fqn: str = ""
    #: Enclosing member (method) for ``calls`` relations, so a caller can list
    #: "what does method M call". Empty string for class-level relations
    #: (extends/implements/uses_type) and for extractors that do not track it.
    source_method: str = ""
    #: Line of the (first) call site for ``calls`` relations; ``None`` for
    #: class-level relations. Not part of the identity: several calls to the
    #: same target from one method collapse into a single row.
    line_start: int | None = None


@dataclass
class FileExtraction:
    path: str
    content_hash: str
    language: str
    file_role: str  # 'code', 'test', 'doc', 'config'
    package_name: str = ""
    class_skeleton: str = ""
    imports: list[str] = field(default_factory=list)
    relations: list[ExtractedRelation] = field(default_factory=list)
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    ui_strings: list[ExtractedString] = field(default_factory=list)
    #: Lot F1 : métadonnées YAML du frontmatter (``title``, ``source``,
    #: ``description``, ...). Vide pour les fichiers sans en-tête ; persisté
    #: en base (table ``doc_meta``) quand non vide.
    frontmatter: dict[str, str] = field(default_factory=dict)


class FileExtractor(Protocol):
    """Contract every language extractor must satisfy.

    Exclusion attributes are MANDATORY: each extractor declares the build
    artifacts of its own language/toolchain (empty frozenset when none).
    extractors/__init__.py aggregates them at import time with direct attribute
    access, so a missing declaration fails loudly at startup instead of
    silently dropping the language's artifacts from the exclusion sets.

    ``OUTPUT_VERSIONS`` is MANDATORY too: it maps every ``language`` value the
    extractor can produce to the current version of its OUTPUT (line spans,
    symbol types, naming, signatures, relations). Bump the entry of a language
    you changed so that language is re-extracted incrementally, leaving other
    languages untouched. Direct attribute access at aggregation time keeps a
    forgotten declaration loud at startup.
    """

    extensions: tuple[str, ...]
    EXCLUDED_DIRS: frozenset[str]
    EXCLUDED_EXTENSIONS: frozenset[str]
    OUTPUT_VERSIONS: ClassVar[dict[str, int]]

    def extract(self, rel_path: str, text: str, content_hash: str) -> FileExtraction: ...


def read_text_robust(path: Path) -> str:
    """Read text trying utf-8 first, then cp1252 and latin-1."""
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def classify_file_role(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/")
    name = Path(norm).name
    if (
        "/src/test/" in norm
        or norm.startswith("src/test/")
        or "/test/" in norm
        or "/tests/" in norm
        or "/__tests__/" in norm
        or "/src/it/" in norm
        or name.startswith("test_")
        or name.endswith("_test.go")
        or name.endswith(
            (
                "Test.java",
                "Tests.java",
                "IT.java",
                "Test.cs",
                "Tests.cs",
                "IT.cs",
                "_test.py",
                ".test.js",
                ".spec.js",
                ".test.ts",
                ".spec.ts",
                ".test.jsx",
                ".spec.jsx",
                ".test.tsx",
                ".spec.tsx",
                "_test.exs",
                "Test.cpp",
                "Tests.cpp",
                "_test.cpp",
                "_test.cc",
                "_test.cxx",
                "_test.dart",
                "Test.kt",
                "Tests.kt",
                "Tests.swift",
                "_test.swift",
                "Tests.m",
                "Tests.mm",
            )
        )
    ):
        return "test"
    if norm.endswith(
        (
            ".java",
            ".sql",
            ".pls",
            ".pkb",
            ".pks",
            ".jsp",
            ".jspx",
            ".tag",
            ".html",
            ".htm",
            ".xhtml",
            ".js",
            ".mjs",
            ".cjs",
            ".jsx",
            ".ts",
            ".tsx",
            ".vue",
            ".py",
            ".rs",
            ".go",
            ".cs",
            ".ex",
            ".exs",
            ".c",
            ".cpp",
            ".cc",
            ".cxx",
            ".c++",
            ".hpp",
            ".hh",
            ".hxx",
            ".h++",
            ".h",
            ".prisma",
            ".css",
            ".scss",
            ".dart",
            ".kt",
            ".swift",
            ".m",
            ".mm",
        )
    ):
        return "code"
    if norm.endswith(".md"):
        return "doc"
    return "config"
