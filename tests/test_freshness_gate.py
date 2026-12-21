"""Freshness gate at search time (2026-12-10, Lot E rework 2026-12-19).

Two mechanisms are covered here:
1. ``search`` does NOT re-index by default (``--no-reindex`` is the default
   behaviour; ``--reindex`` forces a refresh); when it does refresh, returned
   line spans match the on-disk state.
2. ``annotate_staleness`` flags hits whose file changed (or disappeared) after
   it was indexed — the residual state when re-indexing is skipped or fails.
"""

from __future__ import annotations

import hashlib
import io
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
from iacorrect.db import connect, init_schema
from iacorrect.extractors import read_text_robust, sha256_text
from iacorrect.indexer import index_repository
from iacorrect.retriever import RetrievalHit, annotate_staleness

_ENV_KEYS = {"IACORRECT_DB_PATH", "IACORRECT_REPO", "IACORRECT_ROOT", "EMBEDDING_MODEL"}

_INDEXED_APP = "def alpha():\n    return 1\n"
_MODIFIED_APP = "def alpha():\n    return 2  # edited after indexing\n"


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


def _fake_make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
    api_key: str | None = None,
) -> _DeterministicEmbedder:
    """Drop-in replacement for iacorrect.embeddings.make_embedder in tests."""
    return _DeterministicEmbedder(model_name, cache_dir)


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
    env["IACORRECT_GPU_SIDECAR"] = "off"  # P1-7 : aucun sidecar lancé pendant les tests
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


class TestAnnotateStaleness(unittest.TestCase):
    """Unit tests for the post-retrieval staleness marking."""

    def _setup(self) -> tuple[Path, Path]:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        repo = root / "repo"
        repo.mkdir()
        (repo / "a.py").write_text(_INDEXED_APP, encoding="utf-8")
        (repo / "b.py").write_text("beta\n", encoding="utf-8")
        db = root / "index.db"
        conn = connect(db)
        init_schema(conn, 16)
        conn.execute(
            "INSERT INTO files(path, content_hash, file_role) VALUES (?, ?, 'code')",
            ("a.py", sha256_text(_INDEXED_APP)),
        )
        conn.execute(
            "INSERT INTO files(path, content_hash, file_role) VALUES (?, ?, 'code')",
            ("b.py", sha256_text("beta\n")),
        )
        conn.commit()
        conn.close()
        return repo, db

    def test_unchanged_file_is_fresh(self) -> None:
        repo, db = self._setup()
        conn = connect(db)
        hit = RetrievalHit(file_path="a.py", score=1.0)
        self.assertEqual(annotate_staleness(conn, [hit], repo), 0)
        self.assertFalse(hit.stale)
        conn.close()

    def test_modified_file_is_stale(self) -> None:
        repo, db = self._setup()
        (repo / "a.py").write_text(_MODIFIED_APP, encoding="utf-8")
        conn = connect(db)
        hit = RetrievalHit(file_path="a.py", score=1.0)
        self.assertEqual(annotate_staleness(conn, [hit], repo), 1)
        self.assertTrue(hit.stale)
        conn.close()

    def test_deleted_file_is_stale(self) -> None:
        repo, db = self._setup()
        (repo / "a.py").unlink()
        conn = connect(db)
        hit = RetrievalHit(file_path="a.py", score=1.0)
        self.assertEqual(annotate_staleness(conn, [hit], repo), 1)
        self.assertTrue(hit.stale)
        conn.close()

    def test_unindexed_file_is_stale(self) -> None:
        repo, db = self._setup()
        (repo / "ghost.py").write_text("ghost\n", encoding="utf-8")
        conn = connect(db)
        hit = RetrievalHit(file_path="ghost.py", score=1.0)
        self.assertEqual(annotate_staleness(conn, [hit], repo), 1)
        self.assertTrue(hit.stale)
        conn.close()

    def test_each_hit_counted_even_when_same_file(self) -> None:
        repo, db = self._setup()
        (repo / "a.py").write_text(_MODIFIED_APP, encoding="utf-8")
        conn = connect(db)
        hits = [
            RetrievalHit(file_path="a.py", score=1.0),
            RetrievalHit(file_path="a.py", score=0.5),
        ]
        self.assertEqual(annotate_staleness(conn, hits, repo), 2)
        self.assertTrue(all(h.stale for h in hits))
        conn.close()


class TestSearchFreshnessGate(unittest.TestCase):
    """End-to-end: the CLI ``search`` command keeps the index fresh on demand."""

    def _make_indexed_repo(self, root: Path) -> tuple[Path, Settings]:
        repo = root / "repo"
        repo.mkdir()
        (repo / "app.py").write_text(_INDEXED_APP, encoding="utf-8")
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

    def _search(self, repo: Path, db: Path, td: Path, extra: list[str]) -> tuple[int, str, str]:
        argv = ["search", *extra, "--mode", "fts", "--repo", str(repo), "--db", str(db)]
        old_cwd = os.getcwd()
        os.chdir(td)  # hermetic: no iacorrect.toml picked up from the project repo
        try:
            with mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder):
                return _run(argv, {"EMBEDDING_MODEL": "fake-embedder"})
        finally:
            os.chdir(old_cwd)

    def test_reindex_flag_triggers_refresh_and_stays_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)
            (repo / "app.py").write_text(_MODIFIED_APP, encoding="utf-8")

            code, _out, err = self._search(repo, settings.db_path, root, ["alpha", "--reindex"])

            self.assertEqual(code, 0, err)
            self.assertIn("Index rafraîchi", err)
            # The DB now matches disk, so the hit must NOT be flagged stale.
            conn = connect(settings.db_path)
            row = conn.execute("SELECT content_hash FROM files WHERE path = 'app.py'").fetchone()
            conn.close()
            self.assertEqual(row["content_hash"], sha256_text(read_text_robust(repo / "app.py")))
            self.assertNotIn("désynchronisé", err)

    def test_default_does_not_reindex_and_flags_stale(self) -> None:
        """Lot E : sans --reindex, la recherche ne réindexe pas (défaut)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)
            (repo / "app.py").write_text(_MODIFIED_APP, encoding="utf-8")

            code, _out, err = self._search(repo, settings.db_path, root, ["alpha"])

            self.assertEqual(code, 0, err)
            self.assertNotIn("Index rafraîchi", err)
            # The stale hit is flagged for the consumer instead.
            self.assertIn("désynchronisé", err)
            conn = connect(settings.db_path)
            row = conn.execute("SELECT content_hash FROM files WHERE path = 'app.py'").fetchone()
            conn.close()
            self.assertNotEqual(
                row["content_hash"], sha256_text(read_text_robust(repo / "app.py"))
            )

    def test_no_reindex_skips_gate_and_flags_stale(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)
            (repo / "app.py").write_text(_MODIFIED_APP, encoding="utf-8")

            code, _out, err = self._search(repo, settings.db_path, root, ["alpha", "--no-reindex"])

            self.assertEqual(code, 0, err)
            self.assertNotIn("Index rafraîchi", err)
            # The stale hit is flagged for the consumer instead.
            self.assertIn("désynchronisé", err)
            conn = connect(settings.db_path)
            row = conn.execute("SELECT content_hash FROM files WHERE path = 'app.py'").fetchone()
            conn.close()
            self.assertNotEqual(row["content_hash"], sha256_text(read_text_robust(repo / "app.py")))

    def test_clean_repo_gate_is_silent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo, settings = self._make_indexed_repo(root)

            code, _out, err = self._search(repo, settings.db_path, root, ["alpha"])

            self.assertEqual(code, 0, err)
            # No changes on disk: the gate runs but reports nothing.
            self.assertNotIn("Index rafraîchi", err)
            self.assertNotIn("désynchronisé", err)


if __name__ == "__main__":
    unittest.main()
