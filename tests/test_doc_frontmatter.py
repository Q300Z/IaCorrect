"""Lot F1 : frontmatter YAML Markdown (title/source/description) → doc_meta.

Le corpus documentaire externe (patterns-lexicon-*) préfixe chaque page d'un
en-tête ``---`` YAML. Ces tests couvrent :

1. le parseur minimal ``iacorrect.frontmatter.parse_frontmatter`` (tolérance
   aux cas pathologiques, aucune nouvelle dépendance) ;
2. l'intégration ``MarkdownExtractor`` : frontmatter exclu du corps,
   numérotation des lignes préservée, squelette enrichi ;
3. la persistance en base : table ``doc_meta`` (migration v8), hiérarchie
   guide/chapitre reconstruite depuis le chemin, purge si le frontmatter
   disparaît.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.extractors.text_extractors import MarkdownExtractor
from iacorrect.frontmatter import MAX_FRONTMATTER_BYTES, parse_frontmatter
from iacorrect.indexer import index_repository

_DOC = """---
title: "Event Sourcing in Python: Optimistic Concurrency and Replay"
source: https://softwarepatternslexicon.com/python/reactive/event-sourcing/
description: "Implement expected-version writes for Python aggregates."
---

Event Sourcing stores the durable facts that changed an aggregate.

## Sub section

More body text.
"""

_NO_FM_DOC = "# Plain title\n\nBody only.\n"


class _DeterministicEmbedder:
    """Embedder déterministe (dimension fixe) pour tests, sans ONNX."""

    def __init__(self, model_name: str, dim: int = 16) -> None:
        self.model_name = model_name
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        check=True,
    )


class TestFrontmatterParser(unittest.TestCase):
    def test_basic_keys_and_quoted_values(self) -> None:
        meta, rest = parse_frontmatter(_DOC)
        self.assertEqual(
            meta["title"], "Event Sourcing in Python: Optimistic Concurrency and Replay"
        )
        self.assertEqual(
            meta["source"], "https://softwarepatternslexicon.com/python/reactive/event-sourcing/"
        )
        self.assertEqual(meta["description"], "Implement expected-version writes for Python aggregates.")
        self.assertTrue(rest.startswith("\nEvent Sourcing stores"))

    def test_unquoted_value(self) -> None:
        meta, _ = parse_frontmatter("---\nsource: https://example.com/a/\n---\nbody\n")
        self.assertEqual(meta["source"], "https://example.com/a/")

    def test_single_quoted_value(self) -> None:
        meta, _ = parse_frontmatter("---\ntitle: 'Hello'\n---\nbody\n")
        self.assertEqual(meta["title"], "Hello")

    def test_dots_closing_delimiter(self) -> None:
        meta, rest = parse_frontmatter("---\ntitle: X\n...\nbody\n")
        self.assertEqual(meta["title"], "X")
        self.assertEqual(rest, "body\n")

    def test_key_case_normalized(self) -> None:
        meta, _ = parse_frontmatter("---\nTitle: X\n---\nbody\n")
        self.assertEqual(meta, {"title": "X"})

    def test_no_frontmatter_returns_text_unchanged(self) -> None:
        text = "# Just markdown\n\nbody\n"
        meta, rest = parse_frontmatter(text)
        self.assertEqual(meta, {})
        self.assertEqual(rest, text)

    def test_dashes_not_at_line_start_ignored(self) -> None:
        text = "Some intro\n\n---\n\ntitle: fake\n---\n"
        meta, rest = parse_frontmatter(text)
        self.assertEqual(meta, {})
        self.assertEqual(rest, text)

    def test_unclosed_block_returns_text_unchanged(self) -> None:
        text = "---\ntitle: X\nno closing delimiter\n"
        meta, rest = parse_frontmatter(text)
        self.assertEqual(meta, {})
        self.assertEqual(rest, text)

    def test_oversized_block_ignored(self) -> None:
        huge = "k: " + "x" * (MAX_FRONTMATTER_BYTES + 10)
        text = f"---\n{huge}\n---\nbody\n"
        meta, rest = parse_frontmatter(text)
        self.assertEqual(meta, {})
        self.assertEqual(rest, text)

    def test_nested_structures_skipped(self) -> None:
        text = "---\ntitle: X\nauthors:\n  - Alice\n  - Bob\nnested: true\n---\nbody\n"
        meta, rest = parse_frontmatter(text)
        # Seules les paires cle: valeur de premier niveau sont retenues.
        self.assertEqual(meta, {"title": "X", "nested": "true"})
        self.assertEqual(rest, "body\n")

    def test_unknown_keys_preserved(self) -> None:
        meta, _ = parse_frontmatter("---\ntitle: X\ncustom: Y\n---\nbody\n")
        self.assertEqual(meta, {"title": "X", "custom": "Y"})


class TestMarkdownExtractorFrontmatter(unittest.TestCase):
    def setUp(self) -> None:
        self.extractor = MarkdownExtractor()

    def test_frontmatter_removed_and_line_numbers_preserved(self) -> None:
        res = self.extractor.extract("g/01/page.md", _DOC, "h")
        self.assertEqual(res.file_role, "doc")
        self.assertEqual(res.frontmatter["title"].startswith("Event Sourcing"), True)
        # Le corps commence après l'en-tête : la première section visible est
        # le texte de l'introduction (pas le frontmatter), et les titres
        # gardent leur numérotation d'origine.
        headings = [s for s in res.symbols if s.name == "Sub section"]
        self.assertEqual(len(headings), 1)
        self.assertEqual(headings[0].start_line, 9)  # ligne 9 du fichier d'origine

    def test_frontmatter_title_used_when_no_headings(self) -> None:
        text = "---\ntitle: Page sans titre ATX\n---\n\nJuste du texte.\n"
        res = self.extractor.extract("x.md", text, "h")
        self.assertEqual(res.symbols[0].name, "Page sans titre ATX")

    def test_skeleton_includes_metadata(self) -> None:
        res = self.extractor.extract("g/01/page.md", _DOC, "h")
        self.assertIn("title: Event Sourcing", res.class_skeleton)
        self.assertIn("source: https://softwarepatternslexicon.com", res.class_skeleton)
        self.assertIn("Sub section", res.class_skeleton)

    def test_no_frontmatter_behaves_as_before(self) -> None:
        res = self.extractor.extract("x.md", _NO_FM_DOC, "h")
        self.assertEqual(res.frontmatter, {})
        self.assertEqual(res.symbols[0].name, "Plain title")
        self.assertEqual(res.symbols[0].start_line, 1)


class TestDocMetaPersistence(HermeticEmbeddingsMixin, unittest.TestCase):
    """Indexation bout-en-bout : frontmatter → table doc_meta."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "patterns").mkdir(parents=True)
        (self.repo / "patterns" / "01-reactive").mkdir()
        (self.repo / "patterns" / "01-reactive" / "page.md").write_text(_DOC, encoding="utf-8")
        (self.repo / "plain.md").write_text(_NO_FM_DOC, encoding="utf-8")
        _git(self.repo, "init", "-q")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "init")
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.repo,
            db_path=self.root / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
        )
        self.embedder = _DeterministicEmbedder("model-a")

    def _doc_meta(self, path: str) -> dict[str, str | None] | None:
        conn = connect(self.settings.db_path)
        try:
            row = conn.execute(
                "SELECT title, source, description, guide, chapter FROM doc_meta"
                " WHERE file_path = ?",
                (path,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def test_frontmatter_persisted_with_guide_chapter(self) -> None:
        index_repository(self.settings, embedder=self.embedder)
        meta = self._doc_meta("patterns/01-reactive/page.md")
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertTrue(meta["title"].startswith("Event Sourcing"))
        self.assertEqual(
            meta["source"], "https://softwarepatternslexicon.com/python/reactive/event-sourcing/"
        )
        self.assertEqual(meta["description"], "Implement expected-version writes for Python aggregates.")
        # Hiérarchie documentaire reconstruite depuis le chemin.
        self.assertEqual(meta["guide"], "patterns")
        self.assertEqual(meta["chapter"], "01-reactive")
        # Fichier sans frontmatter : aucune ligne doc_meta.
        self.assertIsNone(self._doc_meta("plain.md"))

    def test_frontmatter_removal_purges_row(self) -> None:
        index_repository(self.settings, embedder=self.embedder)
        self.assertIsNotNone(self._doc_meta("patterns/01-reactive/page.md"))
        # Le frontmatter est retiré : ré-indexation incrémentale → purge.
        (self.repo / "patterns" / "01-reactive" / "page.md").write_text(
            _DOC[_DOC.index("\n---\n") + 5 :], encoding="utf-8"
        )
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "strip frontmatter")
        index_repository(self.settings, embedder=self.embedder)
        self.assertIsNone(self._doc_meta("patterns/01-reactive/page.md"))

    def test_migration_v8_creates_doc_meta(self) -> None:
        # Base "ancienne" : schéma créé puis ramené à v7 sans doc_meta.
        conn = connect(self.root / "legacy.db")
        init_schema(conn)
        conn.execute("DROP TABLE doc_meta")
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
        conn.close()

        conn = connect(self.root / "legacy.db")
        init_schema(conn)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        conn.close()
        self.assertEqual(version, 8)
        self.assertIn("doc_meta", tables)


if __name__ == "__main__":
    unittest.main()