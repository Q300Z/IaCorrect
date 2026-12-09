"""Per-language default exclusions + SVN svn:ignore support.

Language modules own their build-artifact exclusions via ``EXCLUDED_DIRS`` /
``EXCLUDED_EXTENSIONS`` class attributes; the effective default sets are the
union with a tooling layer (VCS, editors, caches, binaries) defined in
``extractors.base``. User configuration only ever adds on top (never removes).

SVN working copies additionally honour recursive ``svn:ignore`` properties —
the counterpart of ``.gitignore`` for SVN repositories.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

from iacorrect import indexer
from iacorrect.config import Settings, WorkspaceConfig
from iacorrect.extractors import (
    REGISTRY,
    default_excluded_dirs,
    default_excluded_extensions,
)
from iacorrect.extractors.java_extractor import JavaExtractor
from iacorrect.extractors.js_extractor import JsExtractor
from iacorrect.extractors.python_extractor import PythonExtractor
from iacorrect.extractors.vue_extractor import VueExtractor

# Snapshot of the pre-refactor global exclusion lists (regression guard: the
# per-language union must cover everything that used to be excluded globally).
_LEGACY_DIRS = frozenset(
    {
        ".git",
        ".svn",
        ".iacorrect",
        ".cache",
        ".nuxt",
        ".output",
        "output",
        ".next",
        ".svelte-kit",
        ".turbo",
        "dist",
        "target",
        "build",
        "bin",
        "coverage",
        "node_modules",
        "vendor",
        "third_party",
        "third-party",
        "__pycache__",
        ".venv",
        "venv",
        ".idea",
        ".mvn",
        ".gradle",
        ".vscode",
    }
)
_LEGACY_EXTS = frozenset(
    {
        ".class",
        ".jar",
        ".war",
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
        ".min.js",
        ".min.css",
        ".bin",
        ".exe",
    }
)


class TestLanguageExclusionOwnership(unittest.TestCase):
    """Each language module owns its build-artifact exclusions."""

    def test_java_owns_maven_gradle_artifacts(self):
        self.assertLessEqual({"target", ".mvn", ".gradle"}, JavaExtractor.EXCLUDED_DIRS)
        self.assertLessEqual({".class", ".jar", ".war"}, JavaExtractor.EXCLUDED_EXTENSIONS)

    def test_python_owns_bytecode_venvs_and_tool_caches(self):
        self.assertLessEqual(
            {"__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache"},
            PythonExtractor.EXCLUDED_DIRS,
        )

    def test_js_owns_bundler_outputs_and_minified(self):
        self.assertLessEqual(
            {"node_modules", ".next", ".nuxt", ".svelte-kit", ".turbo", "dist"},
            JsExtractor.EXCLUDED_DIRS,
        )
        self.assertLessEqual({".min.js", ".min.css"}, JsExtractor.EXCLUDED_EXTENSIONS)

    def test_vue_owns_nuxt_vite_outputs(self):
        self.assertLessEqual(
            {"node_modules", "dist", ".output", ".nuxt"}, VueExtractor.EXCLUDED_DIRS
        )

    def test_union_covers_legacy_global_lists(self):
        """Regression guard: refactor must not silently drop any former default."""
        self.assertLessEqual(_LEGACY_DIRS, set(default_excluded_dirs()))
        self.assertLessEqual(_LEGACY_EXTS, set(default_excluded_extensions()))

    def test_all_registered_extractors_expose_valid_attrs(self):
        for extractor in REGISTRY.values():
            dirs = getattr(extractor, "EXCLUDED_DIRS", frozenset())
            exts = getattr(extractor, "EXCLUDED_EXTENSIONS", frozenset())
            self.assertIsInstance(dirs, frozenset)
            self.assertIsInstance(exts, frozenset)


class TestSettingsIntegration(unittest.TestCase):
    def test_settings_defaults_use_registry_aggregate(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(project_root=Path(tmp))
            self.assertLessEqual(_LEGACY_DIRS, set(settings.excluded_dirs))
            self.assertLessEqual(_LEGACY_EXTS, set(settings.excluded_extensions))

    def test_toml_exclude_dirs_only_add_on_top_of_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "iacorrect.toml").write_text(
                '[projects.myrepo]\npath = "."\n\n[index]\nexclude_dirs = ["fixtures", "generated"]\n',
                encoding="utf-8",
            )
            ws = WorkspaceConfig.from_toml(root / "iacorrect.toml")
            self.assertLessEqual(default_excluded_dirs(), set(ws.excluded_dirs))
            self.assertIn("fixtures", ws.excluded_dirs)
            self.assertIn("generated", ws.excluded_dirs)

    def test_dir_exclusion_supports_glob_patterns(self):
        self.assertTrue(indexer._dir_excluded("myapp.egg-info", frozenset({"*.egg-info"})))
        self.assertTrue(indexer._dir_excluded("target", frozenset({"target"})))
        self.assertFalse(indexer._dir_excluded("src", frozenset({"*.egg-info", "target"})))


class TestSvnIgnoreParsing(unittest.TestCase):
    def test_parses_headers_and_indented_values(self):
        out = "foo :\n    *.o\n    *.lo\nbar/baz:\n*.tmp\n"
        self.assertEqual(
            indexer._parse_svn_propget_recursive(out),
            {"foo": ("*.o", "*.lo"), "bar/baz": ("*.tmp",)},
        )

    def test_root_header_maps_to_empty_key(self):
        self.assertEqual(
            indexer._parse_svn_propget_recursive(".: \n*.bak\n"),
            {"": ("*.bak",)},
        )

    def test_skips_negations_and_empty_values(self):
        out = "foo:\n*.o\n!keep.o\n\n"
        self.assertEqual(indexer._parse_svn_propget_recursive(out), {"foo": ("*.o",)})

    def test_empty_output(self):
        self.assertEqual(indexer._parse_svn_propget_recursive(""), {})


class TestSvnIgnoreMatching(unittest.TestCase):
    ignores: ClassVar[dict] = {"foo": ("*.o",), "build": ("*",), "": ("*.bak",)}

    def test_pattern_matches_entry_in_owning_dir(self):
        self.assertTrue(indexer._is_svn_ignored("foo/x.o", self.ignores))

    def test_pattern_does_not_leak_to_other_dirs(self):
        self.assertFalse(indexer._is_svn_ignored("bar/x.o", self.ignores))

    def test_directory_pattern_covers_subtree(self):
        self.assertTrue(indexer._is_svn_ignored("build/artifacts/x.java", self.ignores))

    def test_root_pattern_applies_everywhere(self):
        self.assertTrue(indexer._is_svn_ignored("deep/nested/x.bak", self.ignores))

    def test_none_ignores_is_noop(self):
        self.assertFalse(indexer._is_svn_ignored("anything", None))


class TestSvnIgnoreLoading(unittest.TestCase):
    def setUp(self):
        indexer._SVN_IGNORE_CACHE.clear()
        self.addCleanup(indexer._SVN_IGNORE_CACHE.clear)

    def test_no_svn_dir_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(indexer._load_svn_ignores(Path(tmp)))

    def test_parses_svn_propget_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".svn").mkdir()
            fake = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="gen :\n*.tmp\n", stderr=""
            )
            with mock.patch.object(indexer.subprocess, "run", return_value=fake) as m:
                result = indexer._load_svn_ignores(root)
            self.assertEqual(result, {"gen": ("*.tmp",)})
            m.assert_called_once()
            args = m.call_args[0][0]
            self.assertEqual(args[:4], ["svn", "--non-interactive", "propget", "-R"])

    def test_svn_binary_missing_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".svn").mkdir()
            with mock.patch.object(indexer.subprocess, "run", side_effect=FileNotFoundError()):
                self.assertIsNone(indexer._load_svn_ignores(root))

    def test_svn_failure_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".svn").mkdir()
            fake = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
            with mock.patch.object(indexer.subprocess, "run", return_value=fake):
                self.assertIsNone(indexer._load_svn_ignores(root))

    def test_result_is_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".svn").mkdir()
            fake = subprocess.CompletedProcess(args=[], returncode=0, stdout="g:\n*.x\n", stderr="")
            with mock.patch.object(indexer.subprocess, "run", return_value=fake) as m:
                first = indexer._load_svn_ignores(root)
                second = indexer._load_svn_ignores(root)
            self.assertEqual(first, second)
            m.assert_called_once()


class TestSvnIgnoreWalkIntegration(unittest.TestCase):
    def setUp(self):
        indexer._SVN_IGNORE_CACHE.clear()
        self.addCleanup(indexer._SVN_IGNORE_CACHE.clear)

    def _make_repo(self, root: Path) -> None:
        (root / ".svn").mkdir()
        (root / "src").mkdir()
        (root / "src" / "Main.java").write_text("class Main {}", encoding="utf-8")
        (root / "src" / "Skip.java").write_text("class Skip {}", encoding="utf-8")
        (root / "src" / "ignoredir").mkdir()
        (root / "src" / "ignoredir" / "Deep.java").write_text("class Deep {}", encoding="utf-8")

    def test_walk_skips_svn_ignored_files_and_prunes_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            settings = Settings(project_root=root)
            ignores = {"src": ("Skip.java", "ignoredir")}
            with mock.patch.object(indexer, "_load_svn_ignores", return_value=ignores):
                files = indexer._walk_repo(settings)
            self.assertEqual(files, ["src/Main.java"])

    def test_walk_without_svn_ignores_keeps_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            settings = Settings(project_root=root)
            with mock.patch.object(indexer, "_load_svn_ignores", return_value=None):
                files = indexer._walk_repo(settings)
            self.assertEqual(files, ["src/Main.java", "src/Skip.java", "src/ignoredir/Deep.java"])

    def test_is_supported_file_respects_svn_ignores(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            settings = Settings(project_root=root)
            with mock.patch.object(
                indexer, "_load_svn_ignores", return_value={"src": ("Main.java",)}
            ):
                self.assertFalse(indexer._is_supported_file("src/Main.java", settings))
            with mock.patch.object(indexer, "_load_svn_ignores", return_value=None):
                self.assertTrue(indexer._is_supported_file("src/Main.java", settings))


if __name__ == "__main__":
    unittest.main()
