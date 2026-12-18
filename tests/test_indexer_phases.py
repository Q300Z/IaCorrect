"""Unit tests for the index_repository phases (post-split, 2026-12-09).

The god-function was split into testable phases: _open_index_db (consistency
guards incl. the repository-identity / svn-switch guard), _compute_change_set,
_purge_deleted_and_stale, _index_candidate_batches, _finalize_index.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.extractors import EXTRACTOR_VERSION
from iacorrect.indexer import (
    _compute_change_set,
    _open_index_db,
    _purge_deleted_and_stale,
    _walk_repo,
)
from iacorrect.vcs import VcsDiff


class _FakeVcs:
    """Controllable VcsBackend double for phase tests."""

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


class TestOpenIndexDbGuards(HermeticEmbeddingsMixin, unittest.TestCase):
    def _seed_db(self, settings: Settings, **meta: str) -> None:
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(settings.db_path)
        init_schema(conn)
        # Embedding model/dim must match Settings defaults or the model-change
        # guard (not the identity guard under test) would force a rebuild.
        meta.setdefault("embedding_model", settings.embedding_model)
        meta.setdefault("embedding_dim", str(settings.embedding_dim))
        for k, v in meta.items():
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (k, v))
        conn.commit()
        conn.close()

    def test_identity_change_forces_full_rebuild(self) -> None:
        """svn switch regression: same revision number, different checkout identity."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed_db(
                settings,
                last_indexed_commit="150",
                repo_identity="svn:https://x|trunk",
            )
            vcs = _FakeVcs(head="151", identity="svn:https://x|branches/v2")
            _, last_rev, prev_dirty, full = _open_index_db(
                settings, vcs, "151", False, settings.embedding_dim
            )
            self.assertTrue(full)
            self.assertIsNone(last_rev)
            self.assertEqual(prev_dirty, set())

    def test_matching_identity_keeps_incremental(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed_db(
                settings,
                last_indexed_commit="150",
                repo_identity="svn:https://x|trunk",
            )
            vcs = _FakeVcs(head="151", identity="svn:https://x|trunk")
            _, last_rev, _, full = _open_index_db(
                settings, vcs, "151", False, settings.embedding_dim
            )
            self.assertFalse(full)
            self.assertEqual(last_rev, "150")

    def test_legacy_db_without_identity_is_not_forced(self) -> None:
        """Backward compat: pre-identity databases keep incremental behavior."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed_db(settings, last_indexed_commit="150")
            vcs = _FakeVcs(head="150", identity="svn:https://x|trunk")
            _, last_rev, _, full = _open_index_db(
                settings, vcs, "150", False, settings.embedding_dim
            )
            self.assertFalse(full)
            self.assertEqual(last_rev, "150")

    def _seed_file(self, settings: Settings, extractor_version: int | None) -> None:
        conn = connect(settings.db_path)
        if extractor_version is None:
            conn.execute("INSERT INTO files(path, content_hash) VALUES ('src/old.js', 'h1')")
        else:
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/old.js', 'h1', ?)",
                (extractor_version,),
            )
        conn.commit()
        conn.close()

    def test_stale_extractor_version_keeps_incremental(self) -> None:
        """Version bump no longer forces a global rebuild: stale files are
        re-extracted in place by _compute_change_set instead (summaries and
        unchanged vectors survive)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed_db(settings, last_indexed_commit="150", repo_identity="svn:https://x|trunk")
            self._seed_file(settings, extractor_version=None)
            vcs = _FakeVcs(head="150", identity="svn:https://x|trunk")
            _, last_rev, _, full = _open_index_db(
                settings, vcs, "150", False, settings.embedding_dim
            )
            self.assertFalse(full)
            self.assertEqual(last_rev, "150")

    def test_current_extractor_version_keeps_incremental(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            self._seed_db(settings, last_indexed_commit="150", repo_identity="svn:https://x|trunk")
            self._seed_file(settings, extractor_version=EXTRACTOR_VERSION)
            vcs = _FakeVcs(head="150", identity="svn:https://x|trunk")
            _, last_rev, _, full = _open_index_db(
                settings, vcs, "150", False, settings.embedding_dim
            )
            self.assertFalse(full)
            self.assertEqual(last_rev, "150")


class TestComputeChangeSetFullScan(unittest.TestCase):
    def test_full_scan_walks_supported_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "Main.java").write_text("class Main {}", encoding="utf-8")
            (root / "src" / "notes.md").write_text("# hi", encoding="utf-8")
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            candidates, deleted, dirty = _compute_change_set(
                conn, settings, _FakeVcs(), None, "abc123", set()
            )
            self.assertIn("src/Main.java", candidates)
            self.assertEqual(deleted, set())
            self.assertEqual(dirty, set())
            conn.close()


class TestComputeChangeSetStaleVersion(unittest.TestCase):
    def test_stale_extractor_version_files_join_incremental_candidates(self) -> None:
        """Rows indexed with an older (or NULL) extractor version are re-extracted
        in place on the next incremental run, without a global rebuild."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn)
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/old.js', 'h1', NULL)"
            )
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/current.js', 'h2', ?)",
                (EXTRACTOR_VERSION,),
            )
            conn.commit()
            candidates, deleted, _dirty = _compute_change_set(
                conn,
                settings,
                _FakeVcs(head="150", identity="svn:https://x|trunk"),
                "150",
                "150",
                set(),
            )
            self.assertIn("src/old.js", candidates)
            self.assertNotIn("src/current.js", candidates)
            self.assertEqual(deleted, set())
            conn.close()


class TestPurgeDeletedAndStale(unittest.TestCase):
    def test_deleted_and_stale_rows_are_removed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "A.java").write_text("class A {}", encoding="utf-8")
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            conn.execute("INSERT INTO files(path, content_hash) VALUES (?, ?)", ("A.java", "h1"))
            conn.execute(
                "INSERT INTO files(path, content_hash) VALUES (?, ?)", ("ghost.java", "h2")
            )
            conn.commit()

            removed = _purge_deleted_and_stale(conn, settings, {"A.java"})
            self.assertEqual(removed, 2)  # A.java deleted + ghost.java stale
            remaining = {r["path"] for r in conn.execute("SELECT path FROM files")}
            self.assertEqual(remaining, set())
            conn.close()


class TestWalkRepoUnifiedFilter(unittest.TestCase):
    def test_exclude_patterns_apply_in_filesystem_branch(self) -> None:
        """The os.walk branch funnels through _is_supported_file (single source)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src" / "generated").mkdir(parents=True)
            (root / "src" / "Main.java").write_text("class Main {}", encoding="utf-8")
            (root / "src" / "generated" / "Gen.java").write_text("class Gen {}", encoding="utf-8")
            settings = Settings(
                project_root=root,
                db_path=root / ".iacorrect" / "index.db",
                exclude_patterns=("src/generated/*",),
            )
            files = _walk_repo(settings)
            self.assertEqual(files, ["src/Main.java"])


if __name__ == "__main__":
    unittest.main()
