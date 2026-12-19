"""E1 : toutes les variables d'environnement sont préfixées ``IACORRECT_``.

Régession : les anciens noms sans préfixe (``LLM_MODEL``, ``EMBEDDING_URL``,
``SUMMARY_WORKERS``…) pouvaient entrer en collision avec l'environnement
shell d'autres outils. Ils restent acceptés temporairement (rétrocompat,
warning de dépréciation une fois par processus), mais la forme préfixée
prime toujours.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from iacorrect import config as config_mod
from iacorrect.config import Settings

_ALL_KEYS = (
    # Noms préfixés (E1)
    "IACORRECT_LLM_BASE_URL",
    "IACORRECT_LLM_MODEL",
    "IACORRECT_SUMMARY_LLM_BASE_URL",
    "IACORRECT_SUMMARY_LLM_MODEL",
    "IACORRECT_SUMMARY_WORKERS",
    "IACORRECT_EMBEDDING_MODEL",
    "IACORRECT_EMBEDDING_URL",
    # Anciens noms sans préfixe (legacy)
    "LLM_BASE_URL",
    "LLM_MODEL",
    "SUMMARY_LLM_BASE_URL",
    "SUMMARY_LLM_MODEL",
    "SUMMARY_WORKERS",
    "EMBEDDING_MODEL",
    "EMBEDDING_URL",
    # Variables de chemin susceptible de polluer les résolutions
    "IACORRECT_ROOT",
    "IACORRECT_CACHE_DIR",
    "IACORRECT_REPO_DIR",
    "IACORRECT_DB_PATH",
    "IACORRECT_CONFIG",
)


class TestEnvPrefix(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in _ALL_KEYS:
            os.environ.pop(key, None)
        config_mod._legacy_env_warned.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        os.environ["IACORRECT_ROOT"] = self._tmp.name
        os.environ["IACORRECT_CACHE_DIR"] = str(Path(self._tmp.name) / "cache")

    # --- Noms préfixés -------------------------------------------------------

    def test_prefixed_names_are_read(self) -> None:
        os.environ["IACORRECT_LLM_MODEL"] = "model-prefixed"
        os.environ["IACORRECT_LLM_BASE_URL"] = "http://prefixed:11434/v1"
        os.environ["IACORRECT_EMBEDDING_MODEL"] = "prefixed/emb"
        os.environ["IACORRECT_EMBEDDING_URL"] = "http://prefixed-emb:8090/v1"
        os.environ["IACORRECT_SUMMARY_WORKERS"] = "8"
        settings = Settings()
        self.assertEqual(settings.llm_model, "model-prefixed")
        self.assertEqual(settings.llm_base_url, "http://prefixed:11434/v1")
        self.assertEqual(settings.embedding_model, "prefixed/emb")
        self.assertEqual(settings.embedding_url, "http://prefixed-emb:8090/v1")
        self.assertEqual(settings.summary_workers, 8)

    def test_no_env_means_no_warning_and_defaults(self) -> None:
        with self.assertNoLogs("iacorrect.config", level="WARNING"):
            settings = Settings()
        self.assertEqual(settings.embedding_url, None)
        self.assertEqual(settings.llm_model, "qwen4:32b")

    # --- Rétrocompatibilité legacy -------------------------------------------

    def test_legacy_names_still_work_with_deprecation_warning(self) -> None:
        os.environ["LLM_MODEL"] = "model-legacy"
        os.environ["EMBEDDING_URL"] = "http://legacy:8090/v1"
        with self.assertLogs("iacorrect.config", level="WARNING") as logs:
            settings = Settings()
        self.assertEqual(settings.llm_model, "model-legacy")
        self.assertEqual(settings.embedding_url, "http://legacy:8090/v1")
        self.assertTrue(
            any("LLM_MODEL" in line and "IACORRECT_LLM_MODEL" in line for line in logs.output)
        )

    def test_prefixed_takes_precedence_over_legacy(self) -> None:
        os.environ["LLM_MODEL"] = "model-legacy"
        os.environ["IACORRECT_LLM_MODEL"] = "model-prefixed"
        settings = Settings()
        self.assertEqual(settings.llm_model, "model-prefixed")

    def test_deprecation_warning_emitted_once_per_process(self) -> None:
        os.environ["LLM_MODEL"] = "model-legacy"
        with self.assertLogs("iacorrect.config", level="WARNING") as logs:
            Settings()
            Settings()  # seconde instanciation : pas de nouveau warning
        self.assertEqual(len([line for line in logs.output if "LLM_MODEL" in line]), 1)

    def test_summary_base_url_falls_back_to_llm_base_url(self) -> None:
        os.environ["IACORRECT_LLM_BASE_URL"] = "http://main:11434/v1"
        settings = Settings()
        self.assertEqual(settings.summary_llm_base_url, "http://main:11434/v1")

    def test_mixed_legacy_and_prefixed(self) -> None:
        os.environ["SUMMARY_LLM_MODEL"] = "summary-legacy"
        os.environ["IACORRECT_EMBEDDING_MODEL"] = "emb-prefixed"
        settings = Settings()
        self.assertEqual(settings.summary_llm_model, "summary-legacy")
        self.assertEqual(settings.embedding_model, "emb-prefixed")

    # --- Chemin from_toml ------------------------------------------------------

    def test_toml_beats_env_in_from_toml(self) -> None:
        toml_path = Path(self._tmp.name) / "iacorrect.toml"
        toml_path.write_text('[llm]\nmodel = "model-from-toml"\n', encoding="utf-8")
        os.environ["IACORRECT_LLM_MODEL"] = "model-from-env"
        settings = Settings.from_toml(toml_path=toml_path)
        self.assertEqual(settings.llm_model, "model-from-toml")

    def test_from_toml_reads_prefixed_env(self) -> None:
        toml_path = Path(self._tmp.name) / "iacorrect.toml"
        toml_path.write_text("[llm]\n", encoding="utf-8")
        os.environ["IACORRECT_EMBEDDING_MODEL"] = "emb-from-env"
        settings = Settings.from_toml(toml_path=toml_path)
        self.assertEqual(settings.embedding_model, "emb-from-env")

    def test_from_toml_accepts_legacy_env(self) -> None:
        toml_path = Path(self._tmp.name) / "iacorrect.toml"
        toml_path.write_text("[llm]\n", encoding="utf-8")
        os.environ["EMBEDDING_MODEL"] = "emb-legacy-env"
        with self.assertLogs("iacorrect.config", level="WARNING"):
            settings = Settings.from_toml(toml_path=toml_path)
        self.assertEqual(settings.embedding_model, "emb-legacy-env")


if __name__ == "__main__":
    unittest.main()
