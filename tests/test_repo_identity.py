"""Repo identity guardrails (E2E scribejava feedback, 2026-12-09).

Root-cause fixes verified here:
1. `repo_root` meta written at index time, exposed by `stats`, and checked by
   read commands (search/analyze/stats) to warn when the index was built for a
   different repository (silent wrong-index trap).
2. Search hints are conditional: `--include-tests` is only suggested when the
   scope is not already enabled AND the index actually contains non-code files.
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from iacorrect import cli
from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.embeddings import pack_vector
from iacorrect.indexer import get_stats, index_repository

_ENV_KEYS = {"IACORRECT_DB_PATH", "IACORRECT_REPO", "IACORRECT_ROOT"}


class _DeterministicEmbedder:
    """Fast 16-dim deterministic embedder (no ONNX download) for index writes."""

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


class _CtlFakeEmbedder:
    """Controllable 4-dim embedder for read paths: 'token' queries align with stored vectors."""

    dim = 4

    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0] if "token" in text.lower() else [0.0, 1.0, 0.0, 0.0]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]


def _ctl_make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
    api_key: str | None = None,
) -> _CtlFakeEmbedder:
    """Drop-in replacement for iacorrect.embeddings.make_embedder in tests."""
    return _CtlFakeEmbedder(model_name, cache_dir)


def _run(argv: list[str]) -> tuple[int, str, str]:
    """Run cli.main() with patched argv/env; return (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
    env["IACORRECT_GPU_SIDECAR"] = "off"  # P1-7 : aucun sidecar lancé pendant les tests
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


def _make_db(
    path: Path,
    roles: tuple[str, ...] = ("code",),
    repo_root: str | None = None,
    with_vectors: bool = False,
) -> None:
    """Minimal index: files with the given roles, optional vectors + repo_root meta."""
    conn = connect(path)
    init_schema(conn, 4)
    for i, role in enumerate(roles):
        conn.execute(
            "INSERT INTO files(path, content_hash, file_role) VALUES (?, ?, ?)",
            (f"f{i}.py", f"h{i}", role),
        )
        if with_vectors:
            item_id = i + 1
            conn.execute(
                "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) "
                "VALUES (?, ?, 'symbol', '1', 'h')",
                (item_id, f"f{i}.py"),
            )
            conn.execute(
                "INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path) "
                "VALUES (?, ?, '1', ?)",
                (item_id, pack_vector([1.0, 0.0, 0.0, 0.0]), f"f{i}.py"),
            )
    if repo_root is not None:
        conn.execute("INSERT INTO meta(key, value) VALUES ('repo_root', ?)", (repo_root,))
    conn.commit()
    conn.close()


def _run_search(td: Path, db: Path, repo: Path, extra: list[str]) -> tuple[int, str, str]:
    """Run `search` hermetically (chdir + fake embedder) and capture outputs."""
    # --no-reindex: these tests probe search output against a hand-built DB; the
    # default freshness gate would re-index the repo and clobber those fixtures.
    argv = ["search", *extra, "--no-reindex", "--repo", str(repo), "--db", str(db)]
    old_cwd = os.getcwd()
    os.chdir(td)
    try:
        with mock.patch("iacorrect.cli.make_embedder", _ctl_make_embedder):
            return _run(argv)
    finally:
        os.chdir(old_cwd)


class TestRepoRootMetaWrite(unittest.TestCase):
    def test_index_stores_repo_root_and_stats_exposes_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            (repo / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
            db = root / "index.db"
            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=db,
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )
            with mock.patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                index_repository(settings, full=True)

            conn = connect(db, read_only=True)
            try:
                meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
                stats = get_stats(conn)
            finally:
                conn.close()
            self.assertEqual(meta.get("repo_root"), str(repo.resolve()))
            self.assertEqual(stats["repo_root"], str(repo.resolve()))


class TestRepoMismatchWarning(unittest.TestCase):
    def test_search_warns_when_index_built_for_another_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo_a, repo_b = td_path / "repo_a", td_path / "repo_b"
            repo_a.mkdir()
            repo_b.mkdir()
            db = td_path / "index.db"
            _make_db(db, repo_root=str(repo_a.resolve()))
            code, _out, err = _run_search(
                td_path, db, repo_b, ["anything", "--mode", "fts", "--top", "3"]
            )
            self.assertEqual(code, 0)
            self.assertIn("Index incohérent", err)
            self.assertIn(str(repo_a.resolve()), err)
            self.assertIn(str(repo_b.resolve()), err)
            self.assertIn("--repo", err, "message must be actionable")

    def test_search_no_warning_when_same_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            _make_db(db, repo_root=str(repo.resolve()))
            code, _out, err = _run_search(
                td_path, db, repo, ["anything", "--mode", "fts", "--top", "3"]
            )
            self.assertEqual(code, 0)
            self.assertNotIn("Index incohérent", err)

    def test_search_no_warning_for_legacy_index_without_meta(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            _make_db(db, repo_root=None)  # legacy index: no repo_root meta
            code, _out, err = _run_search(
                td_path, db, repo, ["anything", "--mode", "fts", "--top", "3"]
            )
            self.assertEqual(code, 0)
            self.assertNotIn("Index incohérent", err, "backward compatibility")

    def test_stats_warns_on_mismatch_but_still_emits_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo_a, repo_b = td_path / "repo_a", td_path / "repo_b"
            repo_a.mkdir()
            repo_b.mkdir()
            db = td_path / "index.db"
            _make_db(db, repo_root=str(repo_a.resolve()))
            old_cwd = os.getcwd()
            os.chdir(td_path)
            try:
                code, out, err = _run(["stats", "--repo", str(repo_b), "--db", str(db)])
            finally:
                os.chdir(old_cwd)
            self.assertEqual(code, 0)
            self.assertIn("Index incohérent", err)
            self.assertIn("repo_root", out, "stats JSON exposes the index identity")


class TestSearchHintConditions(unittest.TestCase):
    def test_hint_shown_when_non_code_files_indexed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            _make_db(db, roles=("test",))  # only test files -> zero code hits
            code, out, _err = _run_search(td_path, db, repo, ["zzzabsent", "--mode", "fts"])
            self.assertEqual(code, 0)
            self.assertIn("Aucun résultat trouvé.", out)
            self.assertIn("Astuce : relancez avec --include-tests", out)

    def test_hint_hidden_when_index_code_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            _make_db(db, roles=("code",))  # code-only corpus: include-tests is a no-op
            code, out, _err = _run_search(td_path, db, repo, ["zzzabsent", "--mode", "fts"])
            self.assertEqual(code, 0)
            self.assertIn("Aucun résultat trouvé.", out)
            self.assertNotIn("Astuce", out, "hint must not suggest a no-op scope widening")

    def test_hint_hidden_with_include_tests(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            _make_db(db, roles=("test",))
            code, out, _err = _run_search(
                td_path, db, repo, ["zzzabsent", "--mode", "fts", "--include-tests"]
            )
            self.assertEqual(code, 0)
            self.assertNotIn("Astuce", out)

    def test_min_sim_message_omits_include_hint_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            repo = td_path / "repo"
            repo.mkdir()
            db = td_path / "index.db"
            # Code + test corpus: the hint is meaningful (test files exist) and
            # role-aware — it must appear only while --include-tests is off.
            _make_db(db, roles=("code", "test"), with_vectors=True)
            # 'zzzweak' embeds to the orthogonal vector -> sim 0 -> filtered at 0.99
            code, out, err = _run_search(
                td_path, db, repo, ["zzzweak", "--min-sim", "0.99", "--include-tests"]
            )
            self.assertEqual(code, 0)
            self.assertIn("faible pertinence filtré(s)", err)
            self.assertIn("au-dessus du seuil --min-sim 0.99", out)
            self.assertNotIn("utilisez --include-tests", out)
            code, out2, _err = _run_search(td_path, db, repo, ["zzzweak", "--min-sim", "0.99"])
            self.assertIn("utilisez --include-tests", out2, "hint kept when not enabled")


if __name__ == "__main__":
    unittest.main()
