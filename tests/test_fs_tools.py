"""Unit tests for path-hardened filesystem helpers (fs_tools)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from iacorrect.fs_tools import read_source_slice, safe_resolve


class TestSafeResolve(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.root = base / "repo"
        self.root.mkdir()
        (self.root / "src").mkdir()
        (self.root / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
        self.outside_file = base / "outside.txt"
        self.outside_file.write_text("secret", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_relative_path(self) -> None:
        self.assertEqual(safe_resolve(self.root, "src/main.py"), self.root / "src" / "main.py")

    def test_dot_returns_root(self) -> None:
        self.assertEqual(safe_resolve(self.root, "."), self.root)

    def test_missing_path_still_resolves(self) -> None:
        # safe_resolve hardens the path, it does not check existence.
        self.assertEqual(safe_resolve(self.root, "src/missing.py"), self.root / "src" / "missing.py")

    def test_empty_and_blank_paths_rejected(self) -> None:
        self.assertIsNone(safe_resolve(self.root, ""))
        self.assertIsNone(safe_resolve(self.root, "   "))

    def test_absolute_paths_rejected(self) -> None:
        self.assertIsNone(safe_resolve(self.root, "/etc/passwd"))
        self.assertIsNone(safe_resolve(self.root, "\\etc\\passwd"))

    def test_dotdot_rejected(self) -> None:
        self.assertIsNone(safe_resolve(self.root, ".."))
        self.assertIsNone(safe_resolve(self.root, "../outside.txt"))
        self.assertIsNone(safe_resolve(self.root, "src/../../outside.txt"))

    def test_external_symlink_rejected(self) -> None:
        link = self.root / "leak.txt"
        link.symlink_to(self.outside_file)
        self.assertIsNone(safe_resolve(self.root, "leak.txt"))


class TestReadSourceSlice(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / "file.txt").write_text(
            "line1\nline2\nline3\nline4\nline5\n", encoding="utf-8"
        )
        (self.root / "empty.txt").write_text("", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_basic_slice_numbered(self) -> None:
        text, s, e = read_source_slice(self.root, "file.txt", 1, 3)
        self.assertEqual(text, "1: line1\n2: line2\n3: line3")
        self.assertEqual((s, e), (1, 3))

    def test_start_clamped_to_one(self) -> None:
        _, s, e = read_source_slice(self.root, "file.txt", 0, 2)
        self.assertEqual((s, e), (1, 2))
        _, s, e = read_source_slice(self.root, "file.txt", -5, 2)
        self.assertEqual((s, e), (1, 2))

    def test_end_clamped_to_file_length(self) -> None:
        text, s, e = read_source_slice(self.root, "file.txt", 1, 99)
        self.assertEqual((s, e), (1, 5))
        self.assertNotIn("truncated", text)

    def test_max_lines_truncation_marker(self) -> None:
        text, s, e = read_source_slice(self.root, "file.txt", 1, 5, max_lines=3)
        self.assertEqual((s, e), (1, 3))
        self.assertTrue(text.endswith("... (truncated at line 3 of 5)"))

    def test_start_beyond_file_length(self) -> None:
        text, s, e = read_source_slice(self.root, "file.txt", 10, 12)
        self.assertEqual(text, "<start_line 10 > file length 5>")
        self.assertEqual((s, e), (0, 0))

    def test_missing_file(self) -> None:
        text, s, e = read_source_slice(self.root, "nope.txt", 1, 5)
        self.assertEqual(text, "<file missing: nope.txt>")
        self.assertEqual((s, e), (0, 0))

    def test_invalid_path_denied(self) -> None:
        text, s, e = read_source_slice(self.root, "../outside.txt", 1, 5)
        self.assertEqual(text, "<access denied: invalid path '../outside.txt'>")
        self.assertEqual((s, e), (0, 0))

    def test_empty_file(self) -> None:
        text, s, e = read_source_slice(self.root, "empty.txt", 1, 5)
        self.assertEqual(text, "<empty file>")
        self.assertEqual((s, e), (0, 0))


if __name__ == "__main__":
    unittest.main()