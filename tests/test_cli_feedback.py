"""CLI feedback: explicit, actionable errors instead of raw tracebacks."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from iacorrect import cli


def _run_main(argv: list[str]) -> tuple[int, str]:
    """Run cli.main() with patched argv, returning (exit_code, stderr)."""
    err = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, err.getvalue()
    return 0, err.getvalue()


class TestCliFeedback(unittest.TestCase):
    def test_stats_missing_index_explicit_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope" / "index.db"
            code, err = _run_main(["stats", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertIn(str(missing), err)
            self.assertIn("iacorrect index", err)
            self.assertNotIn("Traceback", err)

    def test_search_missing_index_fails_before_model_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope" / "index.db"
            code, err = _run_main(["search", "anything", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertNotIn("Traceback", err)

    def test_analyze_missing_index_explicit_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "nope" / "index.db"
            code, err = _run_main(["analyze", "bug", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertNotIn("Traceback", err)

    def test_corrupt_db_clean_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "corrupt.db"
            bad.write_bytes(b"not a sqlite database at all" * 16)
            code, err = _run_main(["stats", "--repo", td, "--db", str(bad)])
            self.assertEqual(code, 1)
            self.assertIn("Erreur SQLite", err)
            self.assertNotIn("Traceback", err)

    def test_unknown_project_lists_available(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml = Path(td) / "iacorrect.toml"
            toml.write_text('[projects.mineur]\npath = "."\n', encoding="utf-8")
            code, err = _run_main(["stats", "--config", str(toml), "--project", "inexistant"])
            self.assertEqual(code, 1)
            self.assertIn("Projet inconnu", err)
            self.assertIn("inexistant", err)
            self.assertIn("mineur", err)
            self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()