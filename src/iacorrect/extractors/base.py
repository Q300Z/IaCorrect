"""Base models, protocol, and shared file helpers for modular extractors."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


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
    extensions: tuple[str, ...]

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
