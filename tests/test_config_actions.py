"""E4 : actions ``config init`` / ``config validate`` + extensions ``config show``.

``config init`` génère un iacorrect.toml modèle (jamais d'écrasement sans
``--force``) ; ``config validate`` vérifie la configuration résolue
(OK/WARN/FAIL, exit 1 sur FAIL) sans jamais lancer de sidecar ni sonder le
réseau. ``config show`` liste désormais les variables d'environnement
IaCorrect définies (legacy marquées pour migration) et l'état de la
détection GPU auto.

Hermeticité : détection GPU désactivée + sidecar off (mixin partagé), toml
fabriqués dans des répertoires temporaires, aucune sonde réseau.
"""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin
from test_doctor import _run_cli

# Variables influençant la configuration résolue : nettoyées à chaque test
# (y compris les anciens noms sans préfixe acceptés en rétrocompat E1).
_CLEAN_ENV_KEYS = (
    "IACORRECT_CONFIG",
    "IACORRECT_ROOT",
    "IACORRECT_CACHE_DIR",
    "IACORRECT_REPO_DIR",
    "IACORRECT_DB_PATH",
    "IACORRECT_MAX_RAM_MB",
    "IACORRECT_MIN_FREE_RAM_MB",
    "IACORRECT_LLM_BASE_URL",
    "IACORRECT_LLM_MODEL",
    "IACORRECT_SUMMARY_LLM_BASE_URL",
    "IACORRECT_SUMMARY_LLM_MODEL",
    "IACORRECT_SUMMARY_WORKERS",
    "IACORRECT_EMBEDDING_MODEL",
    "IACORRECT_EMBEDDING_URL",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "SUMMARY_LLM_BASE_URL",
    "SUMMARY_LLM_MODEL",
    "SUMMARY_WORKERS",
    "EMBEDDING_MODEL",
    "EMBEDDING_URL",
)


class _ConfigTestBase(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()  # détection GPU désactivée + sidecar off (hermeticity)
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for key in _CLEAN_ENV_KEYS:
            os.environ.pop(key, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self._cwd = Path.cwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self._cwd)

    def _write_toml(self, content: str, name: str = "iacorrect.toml") -> Path:
        toml = self.repo / name
        toml.write_text(content, encoding="utf-8")
        return toml


# ---------------------------------------------------------------------- init


class TestConfigInit(_ConfigTestBase):
    def test_init_creates_valid_template_with_dir_name(self) -> None:
        code, out, err = _run_cli(["config", "init"])
        self.assertEqual(code, 0, err)
        toml = self.repo / "iacorrect.toml"
        self.assertTrue(toml.is_file())
        data = tomllib.loads(toml.read_text(encoding="utf-8"))
        # nom de projet = nom du répertoire cible ; « path » est facultatif
        # (convention v3 : défaut = répertoire du toml → clé omise).
        self.assertIn("repo", data["projects"])
        self.assertNotIn("path", data["projects"]["repo"])
        self.assertIn("Configuration écrite", out)

    def test_init_refuses_overwrite_without_force(self) -> None:
        original = "# existant\n"
        self._write_toml(original)
        code, _out, err = _run_cli(["config", "init"])
        self.assertEqual(code, 1)
        self.assertIn("existe déjà", err)
        self.assertEqual((self.repo / "iacorrect.toml").read_text(encoding="utf-8"), original)

    def test_init_force_overwrites(self) -> None:
        self._write_toml("# existant\n")
        code, _out, err = _run_cli(["config", "init", "--force"])
        self.assertEqual(code, 0, err)
        data = tomllib.loads((self.repo / "iacorrect.toml").read_text(encoding="utf-8"))
        self.assertIn("repo", data["projects"])

    def test_init_name_option(self) -> None:
        code, _out, err = _run_cli(["config", "init", "--name", "mon-projet"])
        self.assertEqual(code, 0, err)
        data = tomllib.loads((self.repo / "iacorrect.toml").read_text(encoding="utf-8"))
        self.assertIn("mon-projet", data["projects"])

    def test_init_sanitizes_non_ascii_project_name(self) -> None:
        code, _out, err = _run_cli(["config", "init", "--name", "café résumé"])
        self.assertEqual(code, 0, err)
        data = tomllib.loads((self.repo / "iacorrect.toml").read_text(encoding="utf-8"))
        # accents et espaces → "_" : clé TOML bare ASCII uniquement
        self.assertIn("caf__r_sum_", data["projects"])

    def test_init_repo_option_targets_other_directory(self) -> None:
        other = self.tmp / "autre"
        other.mkdir()
        code, _out, err = _run_cli(["config", "init", "--repo", str(other)])
        self.assertEqual(code, 0, err)
        self.assertTrue((other / "iacorrect.toml").is_file())
        self.assertFalse((self.repo / "iacorrect.toml").exists())

    def test_init_template_e5_explicit_defaults_all_sections(self) -> None:
        """Lot E5 : le modèle écrit TOUTES les valeurs par défaut explicitement,
        avec [memory] et [docs] (commentée, lot F)."""
        code, _out, err = _run_cli(["config", "init"])
        self.assertEqual(code, 0, err)
        raw = (self.repo / "iacorrect.toml").read_text(encoding="utf-8")
        data = tomllib.loads(raw)
        # Note d'en-tête : retirer une clé pour suivre les défauts futurs.
        self.assertIn("retirez une clé", raw)
        # Sections complètes — [memory] présente, [docs] uniquement commentée.
        for section in ("llm", "embeddings", "storage", "memory", "index", "search", "analyze", "query"):
            self.assertIn(section, data)
        self.assertNotIn("docs", data, "[docs] doit rester commentée (lot F)")
        self.assertIn("# [docs]", raw)
        # [search] : défauts Lot E explicites (code seul, pas de réindex).
        self.assertFalse(data["search"]["include_tests"])
        self.assertFalse(data["search"]["include_docs"])
        self.assertTrue(data["search"]["no_reindex"])
        # [memory] : clés anti-OOM explicites.
        for key in ("max_ram_percent", "min_free_ram_mb", "embed_batch_size", "index_batch_files"):
            self.assertIn(key, data["memory"])
        # Le projet est bien déclaré avec son path.
        self.assertIn("repo", data["projects"])


# ------------------------------------------------------------------ validate


class TestConfigValidate(_ConfigTestBase):
    VALID_TOML = """\
[projects.mon_projet]
path = "."

[llm]
model = "modele-test"
"""

    def test_validate_valid_config_exits_zero(self) -> None:
        self._write_toml(self.VALID_TOML)
        code, out, err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, err + out)
        self.assertIn("VALIDE", out)
        self.assertIn("Projet 'mon_projet'", out)

    def test_validate_missing_project_path_fails(self) -> None:
        self._write_toml('[projects.absent]\npath = "./n-existe-pas"\n')
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 1)
        self.assertIn("Chemin introuvable", out)

    def test_validate_missing_path_key_is_ok(self) -> None:
        """Convention v3 : « path » facultatif (défaut = répertoire du toml)."""
        self._write_toml('[projects.sans_path]\nvcs = "git"\n')
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, out)
        self.assertIn("path implicite", out)

    def test_validate_bad_vcs_fails(self) -> None:
        self._write_toml('[projects.p]\npath = "."\nvcs = "mercurial"\n')
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 1)
        self.assertIn("vcs invalide", out)

    def test_validate_unknown_section_warns_but_passes(self) -> None:
        self._write_toml(self.VALID_TOML + "\n[truc]\ncle = 1\n")
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, out)
        self.assertIn("Section inconnue [truc]", out)

    def test_validate_legacy_env_warns_with_migration_hint(self) -> None:
        self._write_toml(self.VALID_TOML)
        os.environ["LLM_MODEL"] = "ancien-modele"
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, out)
        self.assertIn("déprécié", out)
        self.assertIn("IACORRECT_LLM_MODEL", out)

    def test_validate_bad_workers_env_fails(self) -> None:
        self._write_toml(self.VALID_TOML)
        os.environ["IACORRECT_SUMMARY_WORKERS"] = "beaucoup"
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 1)
        self.assertIn("Valeur invalide", out)

    def test_validate_bad_url_env_fails(self) -> None:
        self._write_toml(self.VALID_TOML)
        os.environ["IACORRECT_LLM_BASE_URL"] = "pas-une-url"
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 1)
        self.assertIn("URL invalide", out)

    def test_validate_empty_toml_warns(self) -> None:
        self._write_toml("# rien\n")
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, out)
        self.assertIn("Fichier vide", out)

    def test_validate_without_toml_is_informational(self) -> None:
        code, out, _err = _run_cli(["config", "validate"])
        self.assertEqual(code, 0, out)
        self.assertIn("aucun fichier", out)

    def test_validate_json_structure(self) -> None:
        self._write_toml(self.VALID_TOML)
        code, out, _err = _run_cli(["config", "validate", "--json"])
        self.assertEqual(code, 0, out)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["fails"], 0)
        self.assertIsInstance(payload["checks"], list)
        titles = " ".join(c["title"] for c in payload["checks"])
        self.assertIn("iacorrect.toml", titles)


# ---------------------------------------------------------------- show (E4)


class TestConfigShowExtensions(_ConfigTestBase):
    def test_text_output_lists_env_section(self) -> None:
        code, out, err = _run_cli(["config", "show"])
        self.assertEqual(code, 0, err)
        self.assertIn("Variables d'environnement IaCorrect définies", out)
        # le mixin hermetic définit IACORRECT_GPU_SIDECAR=off
        self.assertIn("IACORRECT_GPU_SIDECAR=off", out)

    def test_text_output_flags_legacy_env_with_migration(self) -> None:
        os.environ["EMBEDDING_URL"] = "http://legacy:8090/v1"
        code, out, err = _run_cli(["config", "show"])
        self.assertEqual(code, 0, err)
        self.assertIn("EMBEDDING_URL=http://legacy:8090/v1", out)
        self.assertIn("migrer vers IACORRECT_EMBEDDING_URL", out)

    def test_gpu_detection_line_present(self) -> None:
        code, out, err = _run_cli(["config", "show"])
        self.assertEqual(code, 0, err)
        self.assertIn("Embeddings — détection GPU auto", out)
        # hermetic : IACORRECT_EMBEDDING_AUTO_URL="" → détection désactivée
        self.assertIn("aucun serveur — embeddings CPU", out)

    def test_json_env_payload(self) -> None:
        os.environ["IACORRECT_LLM_MODEL"] = "modele-env"
        code, out, err = _run_cli(["config", "show", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        entry = next(
            (e for e in payload["env"] if e["name"] == "IACORRECT_LLM_MODEL"), None
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry["value"], "modele-env")
        self.assertFalse(entry["legacy"])


if __name__ == "__main__":
    unittest.main()