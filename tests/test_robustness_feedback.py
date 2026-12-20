"""Robustness fixes from real-world feedback (2026-12-10).

Covers:
1. ``reset_index_db`` — in-place full rebuild (no file deletion) with a
   deletion fallback for corrupted files (Windows WinError 32 hardening).
2. ``_require_index`` — discovery of existing ``*.db`` indexes in the error.
3. Empty ``iacorrect.toml`` — explicit warning instead of silent defaults.
4. Index/repo mismatch warning — copy-pasteable ``--repo`` suggestion.
5. ``query`` — read-only SQL console (structural enumeration surface).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from iacorrect import cli
from iacorrect.config import Settings
from iacorrect.db import connect, init_schema, reset_index_db
from iacorrect.indexer import index_repository

_ENV_KEYS = {
    "IACORRECT_DB_PATH",
    "IACORRECT_REPO",
    "IACORRECT_ROOT",
    "IACORRECT_CONFIG",
    "EMBEDDING_MODEL",
}

_APP = "def alpha():\n    return 1\n"


class _DeterministicEmbedder:
    """Fast 16-dim deterministic embedder (no ONNX download) for tests."""

    dim = 16

    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(16)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _run(argv: list[str], env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run cli.main() with patched argv/env; return (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
    env.update(env_extra or {})
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        mock.patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, out.getvalue(), err.getvalue()
    return 0, out.getvalue(), err.getvalue()


class TestResetIndexDb(unittest.TestCase):
    """Unit tests for the in-place full-rebuild primitive."""

    def test_reset_clears_data_and_keeps_usable_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "index.db"
            conn = connect(db)
            init_schema(conn, 16)
            conn.execute("INSERT INTO files(path, content_hash) VALUES ('a.py', 'x')")
            conn.commit()
            conn.close()

            reset_index_db(db)

            conn = connect(db)
            init_schema(conn, 16)  # what the caller does after a reset
            count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            conn.close()
            self.assertEqual(count, 0)

    def test_reset_corrupt_file_falls_back_to_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "index.db"
            db.write_bytes(b"this is not a sqlite database at all")

            reset_index_db(db)

            self.assertFalse(db.exists())


class TestMissingIndexDiscovery(unittest.TestCase):
    """The missing-index error lists existing *.db candidates instead of a dead end."""

    def test_error_lists_existing_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            iac_dir = root / ".iacorrect"
            iac_dir.mkdir()

            real = iac_dir / "app.db"
            conn = connect(real)
            init_schema(conn, 16)
            conn.execute("INSERT INTO meta(key, value) VALUES ('repo_root', ?)", ("/srv/app",))
            conn.commit()
            conn.close()
            (iac_dir / "other.db").write_bytes(b"junk")

            old_cwd = os.getcwd()
            os.chdir(root)
            try:
                settings = Settings(
                    project_root=root,
                    repo_dir=root / "repo",
                    db_path=root / "missing" / "index.db",
                    cache_dir=root / ".cache",
                    embedding_model="fake",
                    embedding_dim=16,
                )
                with self.assertRaises(cli.IndexMissingError) as ctx:
                    cli._require_index(settings)
            finally:
                os.chdir(old_cwd)

            message = str(ctx.exception)
            self.assertIn("app.db", message)
            self.assertIn("other.db", message)
            self.assertIn("dépôt : /srv/app", message)
            self.assertIn("--db", message)


class TestEmptyTomlWarning(unittest.TestCase):
    """An empty (or comments-only) iacorrect.toml must warn instead of passing silently."""

    def test_empty_toml_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            toml = root / "iacorrect.toml"
            toml.write_text("", encoding="utf-8")

            old_cwd = os.getcwd()
            os.chdir(root)
            try:
                code, _out, err = _run(["stats", "--config", str(toml)])
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 1)  # default index does not exist
            self.assertIn("Fichier de configuration vide", err)


class TestMismatchHint(unittest.TestCase):
    """The repo-mismatch warning carries a copy-pasteable --repo suggestion."""

    def test_warning_suggests_repo_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            (repo / "app.py").write_text(_APP, encoding="utf-8")
            _git(repo, "init", "-q")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "init")
            db = root / "index.db"
            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=db,
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )
            index_repository(
                settings,
                full=True,
                embedder=_DeterministicEmbedder("fake-embedder", settings.cache_dir),
            )

            other_repo = root / "other"
            other_repo.mkdir()
            old_cwd = os.getcwd()
            os.chdir(root)
            try:
                code, _out, err = _run(
                    ["stats", "--repo", str(other_repo), "--db", str(db)],
                    {"EMBEDDING_MODEL": "fake-embedder"},
                )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 0)
            self.assertIn("Index incohérent", err)
            self.assertIn(f"--repo {repo.resolve()}", err)


class TestQueryCommand(unittest.TestCase):
    """The read-only SQL console enables structural enumeration."""

    def _make_indexed_repo(self, root: Path) -> tuple[Path, Settings]:
        repo = root / "repo"
        repo.mkdir()
        (repo / "app.py").write_text(_APP, encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "init")
        settings = Settings(
            project_root=root,
            repo_dir=repo,
            db_path=root / "index.db",
            cache_dir=root / ".cache",
            embedding_model="fake-embedder",
            embedding_dim=16,
        )
        index_repository(
            settings,
            full=True,
            embedder=_DeterministicEmbedder("fake-embedder", settings.cache_dir),
        )
        return repo, settings

    def _query(
        self, repo: Path, db: Path, td: Path, sql: str, extra: list[str]
    ) -> tuple[int, str, str]:
        argv = ["query", "--sql", sql, *extra, "--repo", str(repo), "--db", str(db)]
        old_cwd = os.getcwd()
        os.chdir(td)  # hermetic: no iacorrect.toml picked up from the project repo
        try:
            return _run(argv)
        finally:
            os.chdir(old_cwd)

    def test_select_returns_rows_as_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)

            code, out, err = self._query(
                repo, settings.db_path, root, "SELECT name FROM symbols", []
            )

            self.assertEqual(code, 0, err)
            self.assertIn("alpha", out)
            self.assertIn("name", out)  # header

    def test_json_output_is_parseable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)

            code, out, err = self._query(
                repo, settings.db_path, root, "SELECT name FROM symbols", ["--json"]
            )

            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["columns"], ["name"])
            self.assertEqual([row["name"] for row in payload["rows"]], ["alpha"])
            self.assertFalse(payload["truncated"])

    def test_write_statement_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)

            code, _out, err = self._query(repo, settings.db_path, root, "DELETE FROM files", [])

            self.assertEqual(code, 1)
            self.assertIn("lecture seule", err)

    def test_invalid_sql_reports_query_error_not_generic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)

            code, _out, err = self._query(repo, settings.db_path, root, "SELECT FROM", [])

            self.assertEqual(code, 1)
            self.assertIn("Requête SQL en échec", err)


if __name__ == "__main__":
    unittest.main()
