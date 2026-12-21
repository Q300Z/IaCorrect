"""Lot P1 (retour terrain Agelid/Logipol V5) : fast-path d'indexation (P1.5),
``stats --storage`` (P1.6) et lectures ``immutable=1`` configurables (P1.7)."""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from iacorrect.config import Settings, WorkspaceConfig
from iacorrect.db import _wal_file_active, connect, init_schema
from iacorrect.indexer import get_storage_stats, index_repository
from iacorrect.indexer.errors import EmbeddingModelMismatchError


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "core.quotePath=false",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=P1 Tests",
            "-c",
            "user.email=p1@iacorrect.invalid",
            "-C",
            str(repo),
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class _DetEmbedder:
    """Vecteur 16-dim déterministe (pas d'ONNX, pas de réseau)."""

    dim = 16

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(16)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return [self._vec(text)]


#: Compteur de constructions d'embedder (P1.5 : le fast-path n'en construit
#: aucun) — vidé par chaque test.
_BUILD_CALLS: list[str] = []


def _fake_make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
    api_key: str | None = None,
) -> _DetEmbedder:
    _BUILD_CALLS.append(model_name)
    return _DetEmbedder()


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text(
        "class A:\n    def f(self):\n        return 1\n", encoding="utf-8"
    )
    (repo / "src" / "b.py").write_text(
        "class B:\n    def g(self):\n        return 2\n", encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "feat: initial two classes")
    return repo


class TestFastPathP1(unittest.TestCase):
    """P1.5 — ``index_repository`` court-circuite un run no-op prouvé."""

    def setUp(self) -> None:
        _BUILD_CALLS.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = _make_repo(self.root)
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.repo,
            db_path=self.root / "data" / "test.db",
            cache_dir=self.root / ".cache",
            embedding_model="fake-embedder",
            embedding_dim=16,
        )

    def _index(self, **kwargs) -> dict:
        with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
            return index_repository(self.settings, **kwargs)

    def test_fast_path_skips_embedder_on_noop_run(self) -> None:
        res1 = self._index()
        self.assertNotIn("up_to_date", res1)
        res2 = self._index()  # persiste le fingerprint E2 + support
        self.assertNotIn("up_to_date", res2)
        self.assertEqual(len(_BUILD_CALLS), 2)
        res3 = self._index()  # fast-path : aucun embedder, aucune écriture
        self.assertTrue(res3.get("up_to_date"))
        self.assertEqual(res3["upserted_files"], 0)
        self.assertEqual(res3["deleted_files"], 0)
        self.assertEqual(res3["stats"]["files_total"], 2)
        self.assertEqual(len(_BUILD_CALLS), 2)  # l'embedder n'a pas été reconstruit
        # Le fast-path n'a rien touché : même HEAD, mêmes fichiers.
        self.assertEqual(res3["head_commit"], res1["head_commit"])

    def test_fast_path_declined_on_content_change(self) -> None:
        self._index()
        self._index()  # fingerprint persisté
        (self.repo / "src" / "a.py").write_text(
            "class A:\n    def f(self):\n        return 42\n", encoding="utf-8"
        )
        res3 = self._index()  # dirty set diffère -> run normal
        self.assertNotIn("up_to_date", res3)
        self.assertEqual(res3["upserted_files"], 1)
        self.assertEqual(len(_BUILD_CALLS), 3)
        res4 = self._index()  # fingerprint re-persisté -> fast-path à nouveau
        self.assertTrue(res4.get("up_to_date"))
        self.assertEqual(len(_BUILD_CALLS), 3)

    def test_fast_path_after_uncommitted_delete(self) -> None:
        self._index()
        self._index()
        (self.repo / "src" / "b.py").unlink()  # suppression non commitée
        res3 = self._index()  # fingerprint « del » diffère -> run normal (purge)
        self.assertNotIn("up_to_date", res3)
        self.assertGreaterEqual(res3["deleted_files"], 1)
        self.assertEqual(res3["stats"]["files_total"], 1)
        res4 = self._index()  # le fingerprint courant inclut la suppression
        self.assertTrue(res4.get("up_to_date"))
        self.assertEqual(res4["stats"]["files_total"], 1)

    def test_fast_path_declined_on_support_config_change(self) -> None:
        self._index()
        self._index()
        # Nouvelle règle d'exclusion : le fingerprint de support change -> le
        # fast-path refuse, le scan stale-rows du run normal purge la ligne.
        self.settings = replace(self.settings, exclude_patterns=("src/b.py",))
        res3 = self._index()
        self.assertNotIn("up_to_date", res3)
        self.assertEqual(res3["stats"]["files_total"], 1)
        res4 = self._index()  # support fingerprint re-persisté
        self.assertTrue(res4.get("up_to_date"))
        self.assertEqual(res4["stats"]["files_total"], 1)

    def test_fast_path_declined_on_embedding_model_change(self) -> None:
        self._index()
        self._index()
        self.settings = replace(self.settings, embedding_model="other-model")
        # Le fail-fast historique est préservé : le fast-path refuse et le run
        # normal lève EmbeddingModelMismatchError.
        with self.assertRaises(EmbeddingModelMismatchError):
            self._index()

    def test_fast_path_declined_with_summarize(self) -> None:
        self._index()
        self._index()
        with patch(
            "iacorrect.indexer.pipeline._generate_class_summaries",
            lambda *a, **k: (0, 0),
        ):
            res3 = self._index(summarize=True)
        # --summarize a du travail même sur un arbre inchangé : pas de fast-path.
        self.assertNotIn("up_to_date", res3)
        self.assertEqual(len(_BUILD_CALLS), 3)

    def test_fast_path_declined_without_db(self) -> None:
        # Base absente : le fast-path refuse silencieusement (run normal ensuite).
        self.assertIsNone(
            __import__(
                "iacorrect.indexer.pipeline", fromlist=["_fast_path_up_to_date"]
            )._fast_path_up_to_date(self.settings)
        )


class TestStorageStatsP1(unittest.TestCase):
    """P1.6 — mesure du stockage (déclencheur de la décision int8, H5)."""

    def test_storage_stats_breakdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=root / "data" / "test.db",
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )
            with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                index_repository(settings, full=True)
            db = settings.db_path
            conn = connect(db, read_only=True)
            try:
                st = get_storage_stats(conn, db)
            finally:
                conn.close()
            self.assertGreater(st["db_file_bytes"], 0)
            self.assertEqual(
                st["total_file_bytes"],
                st["db_file_bytes"] + st["wal_file_bytes"] + st["shm_file_bytes"],
            )
            self.assertGreater(st["allocated_bytes"], 0)
            self.assertIn("files", st["tables"])
            self.assertEqual(st["tables"]["files"]["rows"], 2)
            # Les tables d'ombre des vecteurs (vec0) sont mesurées : c'est le
            # poste dominant à comparer avant de basculer en int8 (H5).
            self.assertTrue(any(name.startswith("vec_") for name in st["tables"]))
            self.assertGreater(
                sum(t["bytes"] for t in st["tables"].values()), 0
            )
            # Sans db_path : pas de mesures fichier.
            conn = connect(db, read_only=True)
            try:
                st2 = get_storage_stats(conn)
            finally:
                conn.close()
            self.assertNotIn("db_file_bytes", st2)


class TestImmutableReadsP1(unittest.TestCase):
    """P1.7 — ``immutable=1`` configurable, rétrogradé si WAL actif."""

    def test_immutable_connect_without_wal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            conn_a = connect(db)
            init_schema(conn_a, 16)
            conn_a.close()  # fermeture = checkpoint + suppression du -wal
            self.assertFalse(_wal_file_active(db))
            conn_b = connect(db, read_only=True, immutable=True)
            try:
                self.assertEqual(
                    conn_b.execute("SELECT COUNT(*) FROM files").fetchone()[0], 0
                )
            finally:
                conn_b.close()

    def test_immutable_connect_falls_back_when_wal_active(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t.db"
            conn_a = connect(db)
            init_schema(conn_a, 16)
            conn_a.execute(
                "INSERT INTO meta(key, value) VALUES ('marker', 'x') "
                "ON CONFLICT(key) DO UPDATE SET value = 'x'"
            )
            conn_a.commit()
            # WAL non vide pendant que le writer est ouvert : immutable=1
            # ignorerait les frames committées -> repli mode=ro obligatoire.
            self.assertTrue(_wal_file_active(db))
            conn_b = connect(db, read_only=True, immutable=True)
            try:
                row = conn_b.execute(
                    "SELECT value FROM meta WHERE key = 'marker'"
                ).fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["value"], "x")
            finally:
                conn_b.close()
                conn_a.close()

    def test_settings_default_off(self) -> None:
        settings = Settings(project_root=Path("."), repo_dir=Path("."), db_path=Path("x.db"))
        self.assertFalse(settings.immutable_reads)

    def test_toml_wiring(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            toml = root / "iacorrect.toml"
            toml.write_text(
                f"[storage]\nimmutable_reads = true\n\n[projects.p]\npath = \"{repo}\"\n",
                encoding="utf-8",
            )
            ws = WorkspaceConfig.from_toml(toml)
            self.assertTrue(ws.storage_immutable_reads)
            s = ws.settings_for_project("p")
            self.assertTrue(s.immutable_reads)
            # Sans section [storage] : défaut False (zéro rupture).
            plain = root / "plain.toml"
            plain.write_text(f"[projects.p]\npath = \"{repo}\"\n", encoding="utf-8")
            ws2 = WorkspaceConfig.from_toml(plain)
            self.assertFalse(ws2.storage_immutable_reads)
            self.assertFalse(ws2.settings_for_project("p").immutable_reads)


class TestStatsCliFlagP1(unittest.TestCase):
    """P1.6 — le drapeau ``--storage`` existe sur ``iacorrect stats``."""

    def test_parser_accepts_storage(self) -> None:
        from iacorrect.cli.parsers import build_parser

        parser = build_parser()
        args = parser.parse_args(["stats", "--storage"])
        self.assertTrue(args.storage)
        args2 = parser.parse_args(["stats"])
        self.assertFalse(args2.storage)


if __name__ == "__main__":
    unittest.main()
