"""Convention de nommage de la base par défaut (2026-12-21, v3).

La base d'un projet porte le nom du projet
(``<projet>/.iacorrect/<nom-du-projet>.db``) au lieu du nom figé
``index.db``. Si le toml épingle explicitement un ``data_dir``
(``[storage]``), l'index y est posé : ``<data_dir>/<nom-du-projet>.db`` ;
sinon (défaut v3), chaque index vit dans le répertoire du projet lui-même.
Repli hérité : si ``<nom>.db`` n'existe pas encore et que ``index.db``
existe, c'est ce dernier qui est utilisé — résolution **pure** (aucun
renommage ici) ; le renommage vers le nom du projet est effectué
atomiquement par ``iacorrect index`` (``migrate_legacy_db_name``).
Un chemin explicite (``db_path``, ``IACORRECT_DB_PATH``,
``[projects.*].db_path``) prime toujours. La clé ``path`` de
``[projects.*]`` est également facultative (défaut : le répertoire du
toml).
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect import cli
from iacorrect.config import Settings, WorkspaceConfig, migrate_legacy_db_name

_ENV_KEYS = (
    "IACORRECT_CONFIG",
    "IACORRECT_ROOT",
    "IACORRECT_DB_PATH",
    "IACORRECT_CACHE_DIR",
    "IACORRECT_REPO_DIR",
)

_TOML_WS = """\
[storage]
data_dir = ".iacorrect"

[projects.foo]
path = "."
vcs = "auto"
"""


class TestDefaultDbNaming(unittest.TestCase):
    def setUp(self) -> None:
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _settings(self, name: str, **kwargs) -> Settings:
        project_root = self.root / name
        project_root.mkdir(parents=True, exist_ok=True)
        return Settings(project_root=project_root, **kwargs)

    # --- Mono-projet (pas de toml) ---

    def test_single_project_default_named_after_project(self) -> None:
        """Premier run sans toml : .iacorrect/<nom-du-projet>.db (pas index.db)."""
        s = self._settings("mon-projet")
        self.assertEqual(s.db_path, self.root / "mon-projet" / ".iacorrect" / "mon-projet.db")
        # Défaut → migration autorisée.
        self.assertFalse(s.db_path_explicit)

    def test_single_project_falls_back_to_legacy_index_db(self) -> None:
        """Projet hérité : résolution pure → index.db (aucun renommage ici)."""
        iacorrect_dir = self.root / "legacy" / ".iacorrect"
        iacorrect_dir.mkdir(parents=True)
        (iacorrect_dir / "index.db").write_bytes(b"legacy")
        s = self._settings("legacy")
        self.assertEqual(s.db_path, iacorrect_dir / "index.db")
        # Chemin issu du défaut (repli hérité) → migration autorisée au
        # prochain `iacorrect index`.
        self.assertFalse(s.db_path_explicit)
        # La résolution est pure : le renommage est fait par `iacorrect index`
        # (voir TestMigrateLegacyDbName).
        self.assertTrue((iacorrect_dir / "index.db").exists())
        self.assertFalse((iacorrect_dir / "legacy.db").exists())

    def test_single_project_prefers_named_db_when_both_exist(self) -> None:
        """Les deux existent → le nom du projet prime, index.db laissé tel quel."""
        iacorrect_dir = self.root / "both" / ".iacorrect"
        iacorrect_dir.mkdir(parents=True)
        (iacorrect_dir / "index.db").write_bytes(b"legacy")
        (iacorrect_dir / "both.db").write_bytes(b"new")
        s = self._settings("both")
        self.assertEqual(s.db_path, iacorrect_dir / "both.db")
        # aucune migration déclenchée : index.db conserve son contenu
        self.assertEqual((iacorrect_dir / "index.db").read_bytes(), b"legacy")

    def test_explicit_db_path_wins_over_convention(self) -> None:
        explicit = self.root / "elsewhere" / "custom.db"
        s = self._settings("explicit", db_path=explicit)
        self.assertEqual(s.db_path, explicit.resolve())

    def test_env_db_path_wins_over_convention(self) -> None:
        env_db = self.root / "env" / "from-env.db"
        os.environ["IACORRECT_DB_PATH"] = str(env_db)
        s = self._settings("envproj")
        self.assertEqual(s.db_path, env_db.resolve())
        # Source explicite → aucune migration possible.
        self.assertTrue(s.db_path_explicit)

    # --- Mode workspace (toml [projects.*]) ---

    def _workspace(self, toml: str = _TOML_WS) -> WorkspaceConfig:
        toml_path = self.root / "ws" / "iacorrect.toml"
        toml_path.parent.mkdir(parents=True, exist_ok=True)
        toml_path.write_text(toml, encoding="utf-8")
        return WorkspaceConfig.from_toml(toml_path)

    def test_workspace_project_default_named_after_project(self) -> None:
        """Projet sans db_path : <data_dir>/<nom-du-projet>.db."""
        ws = self._workspace()
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, self.root / "ws" / ".iacorrect" / "foo.db")

    def test_workspace_falls_back_to_legacy_index_db(self) -> None:
        """Résolution pure aussi en mode workspace (cohérence mono-projet)."""
        iacorrect_dir = self.root / "ws" / ".iacorrect"
        iacorrect_dir.mkdir(parents=True)
        (iacorrect_dir / "index.db").write_bytes(b"legacy")
        ws = self._workspace()
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, iacorrect_dir / "index.db")
        self.assertTrue((iacorrect_dir / "index.db").exists())

    def test_workspace_explicit_db_path_wins(self) -> None:
        toml = _TOML_WS + '\ndb_path = ".iacorrect/custom.db"\n'
        ws = self._workspace(toml)
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, (self.root / "ws" / ".iacorrect" / "custom.db").resolve())
        # db_path épinglé dans le toml → source explicite, pas de migration.
        self.assertTrue(s.db_path_explicit)

    def test_workspace_env_ignored_when_not_respected(self) -> None:
        """--all/--with-deps : IACORRECT_DB_PATH ignoré (plusieurs index)."""
        os.environ["IACORRECT_DB_PATH"] = str(self.root / "env" / "x.db")
        ws = self._workspace()
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, self.root / "ws" / ".iacorrect" / "foo.db")
        # Env ignoré → chemin du défaut → migration autorisée.
        self.assertFalse(s.db_path_explicit)

    def test_workspace_without_data_dir_uses_project_dir(self) -> None:
        """Convention v3 : data_dir absent → <projet>/.iacorrect/<nom>.db."""
        toml = '[projects.foo]\npath = "./repo-foo"\n'
        ws = self._workspace(toml)
        self.assertIsNone(ws.data_dir)
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(
            s.db_path, self.root / "ws" / "repo-foo" / ".iacorrect" / "foo.db"
        )

    def test_workspace_explicit_external_data_dir_wins(self) -> None:
        """data_dir explicite (workspace centralisé) : <data_dir>/<nom>.db."""
        toml = '[storage]\ndata_dir = "../shared"\n\n[projects.foo]\npath = "."\n'
        ws = self._workspace(toml)
        self.assertEqual(ws.data_dir, self.root / "shared")
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, self.root / "shared" / "foo.db")

    def test_workspace_project_without_path_uses_toml_dir(self) -> None:
        """Convention v3 : [projects.x] sans « path » → racine = répertoire du toml."""
        toml = '[projects.foo]\nvcs = "auto"\n'
        ws = self._workspace(toml)
        self.assertEqual(ws.projects["foo"].path, self.root / "ws")
        s = ws.settings_for_project("foo", respect_db_env=False)
        self.assertEqual(s.db_path, self.root / "ws" / ".iacorrect" / "foo.db")


class _FakeEmbedder:
    """Embedder déterministe (sha256, dimension fixe) sans ONNX."""

    def __init__(self, model_name: str, dim: int = 16) -> None:
        self.model_name = model_name
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        import hashlib

        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _fake_make_embedder(model_name: str, cache_dir: Path, *args: object, **kwargs: object):
    return _FakeEmbedder(model_name)


class TestIndexMigrationCli(HermeticEmbeddingsMixin, unittest.TestCase):
    """Contrat CLI : `iacorrect index` migre l'héritage, jamais un chemin explicite."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(
            os.environ,
            {"IACORRECT_EMBEDDING_MODEL": "model-a"},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = self.root / "legacy-projet"
        (self.repo / ".iacorrect").mkdir(parents=True)
        (self.repo / "app.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
        # toml vide à côté du dépôt : from_toml(repo_hint) le trouve et ne
        # définit aucun projet → résolution par défaut (convention).
        (self.repo / "iacorrect.toml").write_text("", encoding="utf-8")
        # Index hérité : base SQLite vide (0 octet = base vide valide).
        (self.repo / ".iacorrect" / "index.db").write_bytes(b"")

    def _index(self, *extra: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = ["index", "--repo", str(self.repo), *extra]
        with (
            mock.patch.object(sys, "argv", ["iacorrect", *argv]),
            mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder),
            mock.patch("iacorrect.indexer.make_embedder", _fake_make_embedder),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                cli.main()
            except SystemExit as exc:
                return (exc.code if isinstance(exc.code, int) else 1), err.getvalue()
        return 0, err.getvalue()

    def test_explicit_db_path_is_never_renamed(self) -> None:
        """`--db .../index.db` explicite : le fichier est un contrat, pas migré."""
        explicit = self.root / "index.db"
        code, err = self._index("--db", str(explicit))
        self.assertEqual(code, 0, err)
        self.assertTrue(explicit.is_file())
        self.assertNotIn("Migration", err)
        # L'héritage du dépôt est laissé intact (pas de bascule de côté).
        self.assertTrue((self.repo / ".iacorrect" / "index.db").exists())
        self.assertFalse((self.repo / ".iacorrect" / "legacy-projet.db").exists())

    def test_legacy_default_db_is_migrated(self) -> None:
        """Défaut sur dépôt hérité : index.db → <nom-du-dépôt>.db (atomique)."""
        legacy = self.repo / ".iacorrect" / "index.db"
        code, err = self._index()
        self.assertEqual(code, 0, err)
        self.assertTrue((self.repo / ".iacorrect" / "legacy-projet.db").is_file())
        self.assertFalse(legacy.exists())
        self.assertIn("Migration", err)


class TestMigrateLegacyDbName(unittest.TestCase):
    """`iacorrect index` applique la convention aux index hérités."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_renames_legacy_and_preserves_content(self) -> None:
        legacy = self.dir / "index.db"
        legacy.write_bytes(b"data")
        err = io.StringIO()
        with redirect_stderr(err):
            new = migrate_legacy_db_name(legacy, "mon-projet")
        self.assertEqual(new, self.dir / "mon-projet.db")
        self.assertEqual(new.read_bytes(), b"data")
        self.assertFalse(legacy.exists())
        self.assertIn("Migration", err.getvalue())

    def test_noop_when_name_already_correct(self) -> None:
        named = self.dir / "mon-projet.db"
        named.write_bytes(b"data")
        self.assertEqual(migrate_legacy_db_name(named, "mon-projet"), named)

    def test_noop_when_preferred_exists_no_silent_switch(self) -> None:
        # Les deux bases existent : aucune bascule silencieuse entre elles.
        legacy = self.dir / "index.db"
        legacy.write_bytes(b"legacy")
        (self.dir / "mon-projet.db").write_bytes(b"new")
        self.assertEqual(migrate_legacy_db_name(legacy, "mon-projet"), legacy)
        self.assertEqual(legacy.read_bytes(), b"legacy")

    def test_noop_when_no_legacy(self) -> None:
        absent = self.dir / "index.db"
        self.assertEqual(migrate_legacy_db_name(absent, "mon-projet"), absent)
        self.assertFalse((self.dir / "mon-projet.db").exists())


if __name__ == "__main__":
    unittest.main()
