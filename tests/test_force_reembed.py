"""Rebuild sur changement de modèle d'embedding : fail-fast + --force-reembed (P0-2).

Régession de l'incident plugin OpenCode (2026-12-18) : un simple désalignement
de configuration (modèle CPU par défaut au lieu du GPU) déclenchait un « full
rebuild » silencieux qui destroyait l'index. Désormais :

- sans --force-reembed : EmbeddingModelMismatchError, index intact ;
- avec --force-reembed (ou --full) : rebuild complet assumé.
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

from hermeticity import HermeticEmbeddingsMixin

from iacorrect import cli
from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.indexer import EmbeddingModelMismatchError, index_repository

_APP = "def alpha():\n    return 1\n"

_ENV_KEYS = {
    "IACORRECT_DB_PATH",
    "IACORRECT_REPO",
    "IACORRECT_ROOT",
    "IACORRECT_CONFIG",
    "EMBEDDING_MODEL",
    "EMBEDDING_URL",
}


class _DeterministicEmbedder:
    """Embedder déterministe (dimension configurable) pour tests, sans ONNX."""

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


def _fake_make_embedder(model_name: str, cache_dir: Path, *args: object, **kwargs: object):
    return _DeterministicEmbedder(str(model_name))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        check=True,
    )


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_APP, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _settings(root: Path, repo: Path, model: str) -> Settings:
    return Settings(
        project_root=root,
        repo_dir=repo,
        db_path=root / "index.db",
        cache_dir=root / ".cache",
        embedding_model=model,
    )


def _meta(db: Path) -> dict[str, str]:
    conn = connect(db)
    try:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()


def _symbol_count(db: Path) -> int:
    conn = connect(db)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
    finally:
        conn.close()


class TestForceReembedGuard(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()  # HermeticEmbeddingsMixin : détection auto GPU désactivée
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = _make_repo(self.root)

    def test_model_change_without_force_raises_and_preserves_index(self) -> None:
        settings = _settings(self.root, self.repo, "model-a")
        index_repository(settings, full=True, embedder=_DeterministicEmbedder("model-a"))
        before = _meta(settings.db_path)
        symbols_before = _symbol_count(settings.db_path)
        self.assertGreater(symbols_before, 0)

        # Même repo, mais la configuration pointe désormais sur un autre modèle.
        changed = _settings(self.root, self.repo, "model-b")
        with self.assertRaises(EmbeddingModelMismatchError) as ctx:
            index_repository(changed, embedder=_DeterministicEmbedder("model-b"))

        self.assertIn("model-a", str(ctx.exception))
        self.assertIn("model-b", str(ctx.exception))
        self.assertIn("--force-reembed", str(ctx.exception))
        # L'index est INTACT : même modèle qu'avant, mêmes symboles.
        after = _meta(settings.db_path)
        self.assertEqual(after["embedding_model"], before["embedding_model"])
        self.assertEqual(_symbol_count(settings.db_path), symbols_before)

    def test_model_change_with_force_reembed_rebuilds(self) -> None:
        settings = _settings(self.root, self.repo, "model-a")
        index_repository(settings, full=True, embedder=_DeterministicEmbedder("model-a"))
        symbols_before = _symbol_count(settings.db_path)

        changed = _settings(self.root, self.repo, "model-b")
        res = index_repository(
            changed, force_reembed=True, embedder=_DeterministicEmbedder("model-b")
        )
        self.assertTrue(res.get("stats"))
        meta = _meta(settings.db_path)
        self.assertEqual(meta["embedding_model"], "model-b")
        # Rebuild complet : les symboles sont retrouvés, vecteurs récalculés.
        self.assertEqual(_symbol_count(settings.db_path), symbols_before)

    def test_dim_change_without_force_raises(self) -> None:
        settings = _settings(self.root, self.repo, "model-a")
        index_repository(
            settings, full=True, embedder=_DeterministicEmbedder("model-a", dim=16)
        )
        # Même nom de modèle mais dimension différente (autre backend).
        with self.assertRaises(EmbeddingModelMismatchError):
            index_repository(
                settings, embedder=_DeterministicEmbedder("model-a", dim=32)
            )

    def test_explicit_full_rebuild_bypasses_guard(self) -> None:
        """--full reste le chemin explicite « reconstruis de zéro »."""
        settings = _settings(self.root, self.repo, "model-a")
        index_repository(settings, full=True, embedder=_DeterministicEmbedder("model-a"))
        changed = _settings(self.root, self.repo, "model-b")
        index_repository(
            changed, full=True, embedder=_DeterministicEmbedder("model-b")
        )
        self.assertEqual(_meta(settings.db_path)["embedding_model"], "model-b")

    def test_same_model_incremental_unaffected(self) -> None:
        settings = _settings(self.root, self.repo, "model-a")
        index_repository(settings, full=True, embedder=_DeterministicEmbedder("model-a"))
        (self.repo / "app.py").write_text(_APP + "\n# edit\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "edit")
        res = index_repository(settings, embedder=_DeterministicEmbedder("model-a"))
        self.assertGreaterEqual(res["upserted_files"], 1)


class TestForceReembedCli(HermeticEmbeddingsMixin, unittest.TestCase):
    """bout-en-bout CLI : index refuse le désalignement, search ne casse pas."""

    def _run(self, argv: list[str], env_extra: dict[str, str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
        env.update(env_extra)
        with (
            mock.patch.object(sys, "argv", ["iacorrect", *argv]),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder),
            mock.patch("iacorrect.indexer.make_embedder", _fake_make_embedder),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                cli.main()
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
                return code, out.getvalue(), err.getvalue()
        return 0, out.getvalue(), err.getvalue()

    def _indexed_repo(self) -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        repo = _make_repo(root)
        settings = _settings(root, repo, "fake-embedder")
        index_repository(
            settings, full=True, embedder=_DeterministicEmbedder("fake-embedder")
        )
        return repo, settings.db_path

    def test_index_without_force_reembed_fails_cleanly(self) -> None:
        repo, db = self._indexed_repo()
        code, _out, err = self._run(
            ["index", "--repo", str(repo), "--db", str(db)],
            {"EMBEDDING_MODEL": "autre-modele"},
        )
        self.assertEqual(code, 1)
        self.assertIn("--force-reembed", err)
        # Index intact malgré l'échec.
        self.assertEqual(_meta(db)["embedding_model"], "fake-embedder")

    def test_index_with_force_reembed_succeeds(self) -> None:
        repo, db = self._indexed_repo()
        code, _out, err = self._run(
            ["index", "--force-reembed", "--repo", str(repo), "--db", str(db)],
            {"EMBEDDING_MODEL": "autre-modele"},
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(_meta(db)["embedding_model"], "autre-modele")

    def test_search_fails_cleanly_on_mismatch(self) -> None:
        """Le garde fail-fast de search refuse des vecteurs d'un autre espace."""
        repo, db = self._indexed_repo()
        code, _out, err = self._run(
            ["search", "alpha", "--mode", "fts", "--repo", str(repo), "--db", str(db)],
            {"EMBEDDING_MODEL": "autre-modele"},
        )
        self.assertEqual(code, 1, err)
        self.assertIn("modèle d'embedding", err)
        # L'index n'a PAS été détruit par la tentative de recherche.
        self.assertEqual(_meta(db)["embedding_model"], "fake-embedder")
        self.assertGreater(_symbol_count(db), 0)


if __name__ == "__main__":
    unittest.main()