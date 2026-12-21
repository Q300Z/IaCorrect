"""Unit tests for the index_repository phases (post-split, 2026-12-09).

The god-function was split into testable phases: _open_index_db (consistency
guards incl. the repository-identity / svn-switch guard), _compute_change_set,
_purge_deleted_and_stale, _index_candidate_batches, _finalize_index.

Lot E (2026-12-19) adds the E2 re-index fingerprint: _compute_change_set now
returns a fourth value (the fingerprint JSON, VCS-incremental path only) and
TestReindexFingerprint pins its short-circuit semantics.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.extractors import EXTRACTOR_VERSION
from iacorrect.indexer import (
    _compute_change_set,
    _finalize_index,
    _open_index_db,
    _purge_deleted_and_stale,
    _walk_repo,
    get_stats,
)
from iacorrect.indexer.pipeline import (
    FINGERPRINT_META_KEY,
    _dirty_set_fingerprint,
    _fingerprint_value,
    _path_set_fingerprint,
    _version_fingerprint,
)
from iacorrect.vcs import VcsDiff


class _FakeVcs:
    """Controllable VcsBackend double for phase tests."""

    name = "svn"
    cochange_limit = 5000

    def __init__(
        self,
        head: str = "150",
        identity: str = "svn:https://x|trunk",
        dirty: tuple[str, ...] = (),
    ) -> None:
        self.head = head
        self.identity = identity
        self.dirty = list(dirty)

    def head_revision(self) -> str:
        return self.head

    def repository_identity(self) -> str:
        return self.identity

    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool:
        return False

    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff:
        return VcsDiff()

    def uncommitted_changes(self) -> VcsDiff:
        return VcsDiff(upsert_paths=list(self.dirty))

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
            candidates, deleted, dirty, _fp = _compute_change_set(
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
            candidates, deleted, _dirty, _fp = _compute_change_set(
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


class TestUnindexedExtensions(unittest.TestCase):
    """P3 : « ce qui existe mais n'est pas indexé » — compte par extension des
    fichiers rejetés uniquement parce qu'aucun extracteur ne les couvre."""

    def test_walk_repo_counts_unsupported_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "Main.java").write_text("class Main {}", encoding="utf-8")
            (root / "src" / "style.css").write_text("a { color: red; }", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "guide.rst").write_text("Guide", encoding="utf-8")
            (root / "docs" / "notes.rst").write_text("Notes", encoding="utf-8")
            (root / "app.log").write_text("line", encoding="utf-8")
            (root / "README").write_text("readme", encoding="utf-8")
            settings = _settings(root)
            unindexed: dict[str, int] = {}
            files = _walk_repo(settings, unindexed=unindexed)
            self.assertEqual(files, ["src/Main.java", "src/style.css"])
            self.assertEqual(unindexed, {".rst": 2, ".log": 1})

    def test_excluded_files_are_not_counted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "vendor").mkdir()
            (root / "vendor" / "lib.rst").write_text("vendored", encoding="utf-8")
            (root / "src").mkdir()
            (root / "src" / "Main.java").write_text("class Main {}", encoding="utf-8")
            settings = _settings(root)
            unindexed: dict[str, int] = {}
            _walk_repo(settings, unindexed=unindexed)
            self.assertEqual(unindexed, {})  # vendor/ is a default-excluded dir

    def test_compute_change_set_full_scan_collects(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "docs").mkdir()
            (root / "docs" / "guide.rst").write_text("Guide", encoding="utf-8")
            (root / "Main.java").write_text("class Main {}", encoding="utf-8")
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            unindexed: dict[str, int] = {}
            _compute_change_set(
                conn, settings, _FakeVcs(), None, "abc123", set(), unindexed=unindexed
            )
            self.assertEqual(unindexed, {".rst": 1})
            conn.close()

    def test_vcs_incremental_path_does_not_collect(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "docs").mkdir()
            (root / "docs" / "guide.rst").write_text("Guide", encoding="utf-8")
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            unindexed: dict[str, int] = {}
            _compute_change_set(
                conn, settings, _FakeVcs(head="150"), "150", "150", set(), unindexed=unindexed
            )
            self.assertEqual(unindexed, {})  # no full walk: previous meta kept
            conn.close()

    def test_finalize_writes_meta_only_when_non_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            vcs = _FakeVcs()

            # Empty / None: no meta write.
            _finalize_index(
                conn, settings, vcs, "150", None, set(), set(), 16,
                had_changes=True, unindexed_extensions={},
            )
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'unindexed_extensions'"
            ).fetchone()
            self.assertIsNone(row)

            # Non-empty: persisted as JSON, sorted by extension (input deliberately
            # unsorted to make the ordering assertion meaningful).
            _finalize_index(
                conn, settings, vcs, "150", None, set(), set(), 16,
                had_changes=True, unindexed_extensions={".rst": 2, ".log": 1},
            )
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'unindexed_extensions'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(list(json.loads(row["value"])), [".log", ".rst"])
            self.assertEqual(json.loads(row["value"]), {".log": 1, ".rst": 2})

            stats = get_stats(conn)
            self.assertEqual(stats["unindexed_extensions"], {".log": 1, ".rst": 2})
            conn.close()

    def test_finalize_preserves_previous_meta_when_not_collecting(self) -> None:
        """Chemin VCS incrémental (ou scan complet sans extension inconnue) :
        la méta `unindexed_extensions` d'un run précédent est conservée, pas
        effacée par un appel avec un dictionnaire vide ou None."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                ("unindexed_extensions", json.dumps({".rst": 3})),
            )
            conn.commit()
            vcs = _FakeVcs()

            for payload in (None, {}):
                _finalize_index(
                    conn, settings, vcs, "151", None, set(), set(), 16,
                    had_changes=True, unindexed_extensions=payload,
                )
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'unindexed_extensions'"
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(json.loads(row["value"]), {".rst": 3})

            stats = get_stats(conn)
            self.assertEqual(stats["unindexed_extensions"], {".rst": 3})
            conn.close()

    def test_stats_defaults_to_empty_dict(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = _settings(root)
            conn = connect(settings.db_path)
            init_schema(conn, 16)
            stats = get_stats(conn)
            self.assertEqual(stats["unindexed_extensions"], {})
            conn.close()


class TestReindexFingerprint(unittest.TestCase):
    """Lot E (E2) : fingerprint de ré-indexation (head, dirty set, versions).

    Le fingerprint est produit par la branche VCS incrémentale de
    _compute_change_set et persisté par _finalize_index uniquement APRÈS le
    travail ; un run qui crashe en cours ne peut donc jamais laisser croire
    l'index « à jour ».
    """

    def _seed(self, root: Path, **meta: str) -> tuple[Settings, object]:
        settings = _settings(root)
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = connect(settings.db_path)
        init_schema(conn)
        meta.setdefault("embedding_model", settings.embedding_model)
        meta.setdefault("embedding_dim", str(settings.embedding_dim))
        for k, v in meta.items():
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (k, v))
        conn.commit()
        return settings, conn

    def test_no_stored_fingerprint_means_no_shortcircuit(self) -> None:
        """Premier run après la mise à niveau E2 : scan complet, fingerprint produit."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings, conn = self._seed(root, last_indexed_commit="150")
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/old.js', 'h1', NULL)"
            )
            conn.commit()
            candidates, _deleted, _dirty, fp = _compute_change_set(
                conn, settings, _FakeVcs(head="150"), "150", "150", set()
            )
            self.assertIn("src/old.js", candidates)
            self.assertIsNotNone(fp)
            self.assertEqual(json.loads(fp)["head"], "150")
            conn.close()

    def test_matching_fingerprint_shortcircuits(self) -> None:
        """Même head, même set dirty, mêmes versions : le scan stale est sauté."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings, conn = self._seed(root, last_indexed_commit="150")
            # Ligne « stale » qui SERAIT candidate sans le court-circuit.
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/old.js', 'h1', NULL)"
            )
            conn.commit()
            fp_dirty = _dirty_set_fingerprint(settings, set())
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    FINGERPRINT_META_KEY,
                    _fingerprint_value("150", fp_dirty, _path_set_fingerprint(set()), _version_fingerprint()),
                ),
            )
            conn.commit()
            candidates, _deleted, _dirty, fp = _compute_change_set(
                conn, settings, _FakeVcs(head="150"), "150", "150", set()
            )
            self.assertEqual(candidates, set())
            self.assertIsNotNone(fp)
            conn.close()

    def test_dirty_file_edit_breaks_shortcircuit(self) -> None:
        """Un fichier édité entre deux runs (taille/mtime changés) force le rescan."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "src" / "a.py").write_text("class A: pass\n", encoding="utf-8")
            settings, conn = self._seed(root, last_indexed_commit="150")
            fp_dirty_before = _dirty_set_fingerprint(settings, {"src/a.py"})
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    FINGERPRINT_META_KEY,
                    _fingerprint_value("150", fp_dirty_before, _path_set_fingerprint(set()), _version_fingerprint()),
                ),
            )
            conn.commit()
            (root / "src" / "a.py").write_text(
                "class A:\n    def f(self):\n        pass\n", encoding="utf-8"
            )
            candidates, _deleted, dirty, _fp = _compute_change_set(
                conn,
                settings,
                _FakeVcs(head="150", dirty=("src/a.py",)),
                "150",
                "150",
                set(),
            )
            self.assertIn("src/a.py", candidates)
            self.assertIn("src/a.py", dirty)
            conn.close()

    def test_content_change_preserving_mtime_and_size_breaks_shortcircuit(self) -> None:
        """Le fingerprint E2 est par CONTENU, pas par mtime+size.

        Trou corrigé : une réécriture qui préserve taille ET mtime (touch -r,
        rewrite à taille égale) doit invalider le court-circuit — sinon
        ``iacorrect index`` skipperait un fichier réellement modifié.
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            a = root / "src" / "a.py"
            original = "class A:\n    pass\n"
            replacement = "class A:\n    pasq\n"  # même longueur, contenu différent
            self.assertEqual(len(original), len(replacement))
            a.write_text(original, encoding="utf-8")
            st_before = a.stat()
            settings, conn = self._seed(root, last_indexed_commit="150")
            fp_dirty_before = _dirty_set_fingerprint(settings, {"src/a.py"})
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    FINGERPRINT_META_KEY,
                    _fingerprint_value("150", fp_dirty_before, _path_set_fingerprint(set()), _version_fingerprint()),
                ),
            )
            conn.commit()
            # Réécriture à taille identique, mtime restauré : le couple
            # (mtime_ns, size) ne bouge pas, le contenu si.
            a.write_text(replacement, encoding="utf-8")
            os.utime(a, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
            self.assertEqual(a.stat().st_size, st_before.st_size)
            self.assertEqual(a.stat().st_mtime_ns, st_before.st_mtime_ns)

            candidates, _deleted, dirty, _fp = _compute_change_set(
                conn,
                settings,
                _FakeVcs(head="150", dirty=("src/a.py",)),
                "150",
                "150",
                set(),
            )
            # Pas de court-circuit : le contenu a changé.
            self.assertIn("src/a.py", candidates)
            self.assertIn("src/a.py", dirty)
            conn.close()

    def test_version_bump_breaks_shortcircuit(self) -> None:
        """Un changement de version d'extracteur invalide le fingerprint stocké."""
        import iacorrect.extractors as extractors_mod

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings, conn = self._seed(root, last_indexed_commit="150")
            conn.execute(
                "INSERT INTO files(path, content_hash, extractor_version) "
                "VALUES ('src/old.js', 'h1', NULL)"
            )
            conn.commit()
            fp_dirty = _dirty_set_fingerprint(settings, set())
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                (
                    FINGERPRINT_META_KEY,
                    _fingerprint_value("150", fp_dirty, _path_set_fingerprint(set()), _version_fingerprint()),
                ),
            )
            conn.commit()
            bumped_version = extractors_mod.EXTRACTOR_VERSION + 999999
            with mock.patch.object(extractors_mod, "EXTRACTOR_VERSION", bumped_version):
                candidates, _deleted, _dirty, fp = _compute_change_set(
                    conn, settings, _FakeVcs(head="150"), "150", "150", set()
                )
            # Pas de court-circuit : la version change -> rescan complet.
            self.assertIn("src/old.js", candidates)
            self.assertEqual(json.loads(fp)["ver"].split("|")[0], str(bumped_version))
            conn.close()

    def test_finalize_writes_fingerprint_even_without_changes(self) -> None:
        """Écriture inconditionnelle du fingerprint, même sans had_changes."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings, conn = self._seed(root, last_indexed_commit="150")
            vcs = _FakeVcs(head="150")
            _finalize_index(
                conn,
                settings,
                vcs,
                "150",
                "150",
                set(),
                set(),
                settings.embedding_dim,
                had_changes=False,
                reindex_fingerprint="fp-1",
            )
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (FINGERPRINT_META_KEY,)
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["value"], "fp-1")
            # Un run ultérieur sans fingerprint (ex. branche no-vcs) ne l'efface pas.
            _finalize_index(
                conn,
                settings,
                vcs,
                "150",
                "150",
                set(),
                set(),
                settings.embedding_dim,
                had_changes=False,
                reindex_fingerprint=None,
            )
            row2 = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (FINGERPRINT_META_KEY,)
            ).fetchone()
            self.assertEqual(row2["value"], "fp-1")
            conn.close()


if __name__ == "__main__":
    unittest.main()
