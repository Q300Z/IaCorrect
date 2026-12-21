"""Tests for per-language extractor output versioning (incremental migration).

A bump of one language's ``OUTPUT_VERSIONS`` entry re-extracts only that
language's files; the global ``EXTRACTOR_VERSION`` stays a floor so bumping it
still re-extracts every language (the pre-existing safety net).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.extractors import (
    EXTRACTOR_VERSION,
    LANGUAGE_VERSIONS,
    expected_version_for,
)
from iacorrect.indexer import _compute_change_set
from iacorrect.vcs import VcsDiff


class _FakeVcs:
    """Controllable VcsBackend double: empty diffs, stable identity."""

    name = "svn"
    cochange_limit = 5000

    def __init__(self, head: str = "150", identity: str = "svn:https://x|trunk") -> None:
        self.head = head
        self.identity = identity

    def head_revision(self) -> str:
        return self.head

    def repository_identity(self) -> str:
        return self.identity

    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool:
        return False

    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff:
        return VcsDiff()

    def uncommitted_changes(self) -> VcsDiff:
        return VcsDiff()

    def cochange_commits(self, since_rev, head_rev, max_files):
        return []


def _settings(root: Path) -> Settings:
    return Settings(project_root=root, db_path=root / ".iacorrect" / "index.db")


class TestExpectedVersionFor(unittest.TestCase):
    def test_declared_language_at_baseline(self) -> None:
        # java, javascript et typescript ont divergé au-dessus du baseline ;
        # l'invariant « langage déclaré au baseline → baseline » est vérifié
        # pour tous les langages encore au baseline.
        at_baseline = [
            lang for lang, ver in LANGUAGE_VERSIONS.items() if ver == EXTRACTOR_VERSION
        ]
        self.assertTrue(at_baseline, "aucun langage au baseline ; bump EXTRACTOR_VERSION")
        for lang in at_baseline:
            self.assertEqual(expected_version_for(lang), EXTRACTOR_VERSION)

    def test_unknown_language_falls_back_to_baseline(self) -> None:
        self.assertEqual(expected_version_for("cobol"), EXTRACTOR_VERSION)

    def test_none_language_falls_back_to_baseline(self) -> None:
        self.assertEqual(expected_version_for(None), EXTRACTOR_VERSION)

    def test_language_diverged_above_baseline_wins(self) -> None:
        bumped = EXTRACTOR_VERSION + 5
        with mock.patch.dict(LANGUAGE_VERSIONS, {"java": bumped}):
            self.assertEqual(expected_version_for("java"), bumped)

    def test_declared_below_baseline_is_floored(self) -> None:
        # The global EXTRACTOR_VERSION acts as a floor: a language can never be
        # expected below the baseline, so a global bump always re-extracts it.
        with mock.patch.dict(LANGUAGE_VERSIONS, {"java": 1}):
            self.assertEqual(expected_version_for("java"), EXTRACTOR_VERSION)


class TestLanguageVersionsRegistry(unittest.TestCase):
    def test_every_produced_language_is_registered(self) -> None:
        expected_languages = {
            "java",
            "javascript",
            "typescript",
            "python",
            "rust",
            "go",
            "csharp",
            "elixir",
            "cpp",
            "prisma",
            "sql",
            "html",
            "jsp",
            "vue",
            "xml",
            "markdown",
            "properties",
            "shell",
            "config",
            "css",
            "scss",
            "dart",
            "kotlin",
            "swift",
            "objc",
            "text",  # TextConfigExtractor (repli configuration/fichiers texte)
        }
        # Équivalence exacte : aucun langage manquant, aucun ajout inattendu.
        self.assertEqual(set(LANGUAGE_VERSIONS), expected_languages)

    def test_no_duplicate_language_with_conflicting_version(self) -> None:
        # Aggregation is fail-fast on conflicts; a successful import means the
        # registry is internally consistent.
        for _lang, ver in LANGUAGE_VERSIONS.items():
            self.assertIsInstance(ver, int)
            self.assertGreaterEqual(ver, EXTRACTOR_VERSION)


class TestPerLanguageIncrementalMigration(unittest.TestCase):
    def _seed(self, settings: Settings, path: str, language: str, version: int) -> None:
        conn = connect(settings.db_path)
        init_schema(conn)
        conn.execute(
            "INSERT INTO files(path, content_hash, extractor_version, language) "
            "VALUES (?, ?, ?, ?)",
            (path, f"h-{path}", version, language),
        )
        conn.commit()
        conn.close()

    def test_bumping_one_language_only_reruns_that_language(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed(settings, "src/Main.java", "java", EXTRACTOR_VERSION)
            self._seed(settings, "src/app.py", "python", EXTRACTOR_VERSION)
            self._seed(settings, "lib/x.dart", "dart", EXTRACTOR_VERSION)

            conn = connect(settings.db_path)
            with mock.patch.dict(LANGUAGE_VERSIONS, {"java": EXTRACTOR_VERSION + 1}):
                candidates, deleted, _dirty, _fp = _compute_change_set(
                    conn,
                    settings,
                    _FakeVcs(head="150", identity="svn:https://x|trunk"),
                    "150",
                    "150",
                    set(),
                )
            conn.close()

            self.assertIn("src/Main.java", candidates)  # java re-extracted
            self.assertNotIn("src/app.py", candidates)  # python untouched
            self.assertNotIn("lib/x.dart", candidates)  # dart untouched (P3)
            self.assertEqual(deleted, set())

    def test_global_baseline_bump_reruns_every_language(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed(settings, "src/Main.java", "java", EXTRACTOR_VERSION)
            self._seed(settings, "src/app.py", "python", EXTRACTOR_VERSION)

            conn = connect(settings.db_path)
            with mock.patch("iacorrect.extractors.EXTRACTOR_VERSION", EXTRACTOR_VERSION + 1):
                candidates, deleted, _dirty, _fp = _compute_change_set(
                    conn,
                    settings,
                    _FakeVcs(head="150", identity="svn:https://x|trunk"),
                    "150",
                    "150",
                    set(),
                )
            conn.close()

            self.assertIn("src/Main.java", candidates)
            self.assertIn("src/app.py", candidates)
            self.assertEqual(deleted, set())


if __name__ == "__main__":
    unittest.main()
