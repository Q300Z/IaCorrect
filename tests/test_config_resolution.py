"""Résolution de la configuration : iacorrect.toml résolu par rapport à --repo.

Régession de l'incident plugin OpenCode (2026-12-18) : le plugin lançait
`iacorrect search --repo <autre-repo>` depuis le CWD d'IaCorrect ; le toml du
dépôt cible n'était pas chargé → modèle d'embedding CPU par défaut →
« Embedding model changed → full rebuild ». Le toml doit désormais être
cherché à côté du dépôt cible (--repo) avant le CWD.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from iacorrect.config import Settings

_TOML_GPU = """\
[projects.goodfood]
vcs = "git"
path = "."
db_path = ".iacorrect/index.db"

[embeddings]
base_url = "http://gpu-host:8090/v1"
"""

_ENV_KEYS = (
    "IACORRECT_CONFIG",
    "IACORRECT_ROOT",
    "IACORRECT_DB_PATH",
    "IACORRECT_CACHE_DIR",
)


class TestRepoRelativeConfigResolution(unittest.TestCase):
    def setUp(self) -> None:
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.repo = root / "target-repo"
        self.elsewhere = root / "caller-cwd"
        self.repo.mkdir()
        self.elsewhere.mkdir()
        (self.repo / "iacorrect.toml").write_text(_TOML_GPU, encoding="utf-8")

    def test_repo_hint_loads_toml_from_target_repo(self) -> None:
        """Settings.from_toml(repo_hint=…) charge le toml du dépôt cible."""
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = Settings.from_toml(repo_hint=self.repo)
        self.assertEqual(settings.embedding_url, "http://gpu-host:8090/v1")

    def test_single_project_auto_selected_when_toml_next_to_repo(self) -> None:
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = Settings.from_toml(repo_hint=self.repo)
        # Projet unique path="." → résolu depuis le répertoire du toml.
        self.assertEqual(settings.repo_dir.resolve(), self.repo.resolve())

    def test_cwd_toml_ignored_when_repo_hint_has_one(self) -> None:
        """Le CWD n'a pas de toml ; celui du dépôt cible prime."""
        (self.elsewhere / "iacorrect.toml").write_text(
            '[embeddings]\nbase_url = "http://wrong:1/v1"\n', encoding="utf-8"
        )
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = Settings.from_toml(repo_hint=self.repo)
        self.assertEqual(settings.embedding_url, "http://gpu-host:8090/v1")

    def test_explicit_toml_path_wins_over_repo_hint(self) -> None:
        explicit = self.elsewhere / "explicit.toml"
        explicit.write_text(
            '[embeddings]\nbase_url = "http://explicit:2/v1"\n', encoding="utf-8"
        )
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = Settings.from_toml(toml_path=explicit, repo_hint=self.repo)
        self.assertEqual(settings.embedding_url, "http://explicit:2/v1")

    def test_iacorrect_config_env_wins_over_repo_hint(self) -> None:
        explicit = self.elsewhere / "env.toml"
        explicit.write_text(
            '[embeddings]\nbase_url = "http://env-config:3/v1"\n', encoding="utf-8"
        )
        os.environ["IACORRECT_CONFIG"] = str(explicit)
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = Settings.from_toml(repo_hint=self.repo)
        self.assertEqual(settings.embedding_url, "http://env-config:3/v1")

    def test_resolve_settings_cli_paths_use_repo_toml(self) -> None:
        """Chemin CLI complet : _resolve_settings(None, None, repo, db)."""
        from iacorrect.cli import _resolve_settings

        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = _resolve_settings(None, None, self.repo, None)
        self.assertEqual(settings.embedding_url, "http://gpu-host:8090/v1")

    def test_resolve_settings_config_path_wins_over_cwd_toml(self) -> None:
        """--config sans --project : toml_path prime sur le toml du CWD (P0-1).

        Régession : `_resolve_settings` oubliait de propager ``--config`` à
        ``Settings.from_toml`` quand ``--project`` était absent ; « --config
        foo.toml » résolvait silencieusement le toml du CWD.
        """
        from iacorrect.cli import _resolve_settings

        (self.elsewhere / "iacorrect.toml").write_text(
            '[embeddings]\nbase_url = "http://wrong-cwd:1/v1"\n', encoding="utf-8"
        )
        chosen = self.repo.parent / "chosen.toml"
        chosen.write_text(
            '[embeddings]\nbase_url = "http://chosen:9/v1"\n', encoding="utf-8"
        )
        with mock.patch.object(Path, "cwd", return_value=self.elsewhere):
            settings = _resolve_settings(None, None, None, None, chosen)
        self.assertEqual(settings.embedding_url, "http://chosen:9/v1")

    def test_no_toml_anywhere_falls_back_to_defaults(self) -> None:
        empty = Path(self._tmp.name) / "empty"
        empty.mkdir()
        with mock.patch.object(Path, "cwd", return_value=empty):
            settings = Settings.from_toml(repo_hint=empty)
        # Pas de toml → défauts (pas d'URL d'embedding distante).
        self.assertIsNone(settings.embedding_url)


if __name__ == "__main__":
    unittest.main()