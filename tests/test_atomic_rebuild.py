"""Rebuild atomique : base temporaire + swap ``os.replace`` (P0-3).

Après l'incident du 2026-12-18, un rebuild complet détruisait l'index avant
même de le reconstruire : toute interruption (crash, OOM, Ctrl-C) laissait un
index vide ou tronqué. Désormais un full rebuild s'écrit dans une base
temporaire (``.<nom>.rebuild-<pid>.tmp``) échangée atomiquement une fois toutes
les phases réussies ; l'index original survit à toute erreur intermédiaire.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.indexer import (
    EmbeddingModelMismatchError,
    _preflight_full_rebuild,
    index_repository,
)

_APP = "def alpha():\n    return 1\n"


class _DeterministicEmbedder:
    """Embedder déterministe (dimension fixe) pour tests, sans ONNX."""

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


def _settings(root: Path, repo: Path, model: str = "model-a") -> Settings:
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


def _rebuild_tmps(db: Path) -> list[Path]:
    """Bases/fichiers temporaires de rebuild résiduels dans le répertoire."""
    return sorted(db.parent.glob(f".{db.name}.rebuild-*"))


class TestAtomicRebuild(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()  # HermeticEmbeddingsMixin : détection auto GPU désactivée
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = _make_repo(self.root)
        self.settings = _settings(self.root, self.repo)
        self.embedder = _DeterministicEmbedder("model-a")

    def _first_index(self) -> None:
        index_repository(self.settings, full=True, embedder=self.embedder)

    def test_full_rebuild_swaps_and_leaves_no_temp_files(self) -> None:
        self._first_index()
        symbols_before = _symbol_count(self.settings.db_path)

        res = index_repository(self.settings, full=True, embedder=self.embedder)

        self.assertTrue(res.get("stats"))
        self.assertGreater(_symbol_count(self.settings.db_path), 0)
        self.assertEqual(_symbol_count(self.settings.db_path), symbols_before)
        # Aucune base temporaire ne traîne après le swap.
        self.assertEqual(_rebuild_tmps(self.settings.db_path), [])

    def test_crash_mid_rebuild_preserves_original_index(self) -> None:
        """Une erreur pendant le rebuild ne détruit jamais l'index existant."""
        self._first_index()
        meta_before = _meta(self.settings.db_path)
        symbols_before = _symbol_count(self.settings.db_path)

        with (
            mock.patch(
                "iacorrect.indexer._index_candidate_batches",
                side_effect=RuntimeError("boom au milieu du rebuild"),
            ),
            self.assertRaises(RuntimeError),
        ):
            index_repository(self.settings, full=True, embedder=self.embedder)

        # Index original INTACT (métadonnées et symboles inchangés)…
        self.assertEqual(_meta(self.settings.db_path), meta_before)
        self.assertEqual(_symbol_count(self.settings.db_path), symbols_before)
        # …et aucune base temporaire résiduelle.
        self.assertEqual(_rebuild_tmps(self.settings.db_path), [])

    def test_failed_swap_keeps_original_and_reports_tmp_path(self) -> None:
        """Si ``os.replace`` échoue (lecteur concurrent), l'ancien index reste."""
        self._first_index()
        meta_before = _meta(self.settings.db_path)
        symbols_before = _symbol_count(self.settings.db_path)

        with (
            mock.patch("os.replace", side_effect=PermissionError(13, "bloqué")),
            mock.patch("time.sleep"),  # pas d'attente réelle entre les reprises
            self.assertRaises(RuntimeError) as ctx,
        ):
            index_repository(self.settings, full=True, embedder=self.embedder)

        message = str(ctx.exception)
        self.assertIn("remplacé", message)
        self.assertIn(str(self.settings.db_path), message)
        # L'index original n'a pas été remplacé.
        self.assertEqual(_meta(self.settings.db_path), meta_before)
        self.assertEqual(_symbol_count(self.settings.db_path), symbols_before)
        # Le nouvel index est conservé sur disque, localisable par l'utilisateur.
        tmps = _rebuild_tmps(self.settings.db_path)
        self.assertTrue(tmps, "la base reconstruite doit être conservée en cas d'échec de swap")
        self.assertTrue(any(p.name.endswith(".tmp") for p in tmps))

    def test_incremental_run_writes_in_place(self) -> None:
        """L'incrémental n'utilise pas de base temporaire ni de swap."""
        self._first_index()
        (self.repo / "app.py").write_text(_APP + "\n# edit\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", "edit")

        res = index_repository(self.settings, embedder=self.embedder)

        self.assertGreaterEqual(res["upserted_files"], 1)
        self.assertEqual(_rebuild_tmps(self.settings.db_path), [])

    def test_stale_rebuild_files_are_cleaned_before_swap(self) -> None:
        """Les temporaires laissées par un run interrompu sont purgées."""
        self._first_index()
        stale = self.root / f".{self.settings.db_path.name}.rebuild-99999.tmp"
        stale.write_bytes(b"stale")
        (self.root / f"{stale.name}-wal").write_bytes(b"stale-wal")

        index_repository(self.settings, full=True, embedder=self.embedder)

        self.assertEqual(_rebuild_tmps(self.settings.db_path), [])

    def test_preflight_is_read_only_decision(self) -> None:
        """Le préflight décide sans écrire : incrémental=False, full=True."""
        self._first_index()
        vcs = mock.Mock()
        # Identité réellement journalisée à l'indexation : le garde d'identité
        # ne doit pas se déclencher sur un incrémental sain.
        vcs.repository_identity.return_value = _meta(self.settings.db_path).get(
            "repo_identity", ""
        )
        vcs.needs_full_rebuild.return_value = False

        self.assertFalse(
            _preflight_full_rebuild(self.settings, vcs, "head1", 16, False, False)
        )
        self.assertTrue(
            _preflight_full_rebuild(self.settings, vcs, "head1", 16, True, False)
        )
        # Désalignement de modèle sans --force-reembed : échec avant toute écriture.
        other = _settings(self.root, self.repo, "model-b")
        with self.assertRaises(EmbeddingModelMismatchError):
            _preflight_full_rebuild(other, vcs, "head1", 16, False, False)
        self.assertEqual(_meta(self.settings.db_path)["embedding_model"], "model-a")


if __name__ == "__main__":
    unittest.main()