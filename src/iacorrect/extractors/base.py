"""Base models, protocol, and shared file helpers for modular extractors."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

#: Bump this whenever extractor OUTPUT changes (line spans, symbol types,
#: naming, signatures) so already-indexed files are re-extracted on the next
#: incremental run even though their content_hash is unchanged. The value is
#: stored per file in files.extractor_version; rows holding an older (or NULL)
#: version are treated as stale by the indexer.
EXTRACTOR_VERSION = 1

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
    relation: str  # 'extends', 'implements', 'uses_type'
    target_type: str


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


class FileExtractor(Protocol):
    """Contract every language extractor must satisfy.

    Exclusion attributes are MANDATORY: each extractor declares the build
    artifacts of its own language/toolchain (empty frozenset when none).
    extractors/__init__.py aggregates them at import time with direct attribute
    access, so a missing declaration fails loudly at startup instead of
    silently dropping the language's artifacts from the exclusion sets.
    """

    extensions: tuple[str, ...]
    EXCLUDED_DIRS: frozenset[str]
    EXCLUDED_EXTENSIONS: frozenset[str]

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
        or name.endswith(
            (
                "Test.java",
                "Tests.java",
                "IT.java",
                "_test.py",
                ".test.js",
                ".spec.js",
                ".test.ts",
                ".spec.ts",
                ".test.jsx",
                ".spec.jsx",
                ".test.tsx",
                ".spec.tsx",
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
        )
    ):
        return "code"
    if norm.endswith(".md"):
        return "doc"
    return "config"
