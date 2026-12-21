"""iacorrect P1-6 : unification des overrides CLI (_apply_cli_overrides).

Avant P1-6, seuls ``index`` (et partiellement ``analyze``) appliquaient les
flags d'inférence ; ``search --embedding-url`` était accepté par le parser
commun puis silencieusement ignoré. Ces tests verrouillent le point de
résolution unique : chaque sous-commande consommant les settings applique
``_apply_cli_overrides``, et l'ordre est CLI > toml > env > défauts.

Hermeticité : aucun réseau réel — URLs mortes (refus de connexion immédiat),
détection GPU désactivée (helper partagé), index fabriqués en temporaire.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin
from test_doctor import _make_index, _run_cli

from iacorrect import cli
from iacorrect.config import Settings

_DEAD_EMBED = "http://127.0.0.1:1/v1"  # port fermé : refus de connexion immédiat
_REMOTE_IDENTITY = f"remote:{_DEAD_EMBED}"


class TestApplyCliOverridesPure(unittest.TestCase):
    """Sémantique du helper partagé, sans parser ni I/O."""

    def _settings(self) -> Settings:
        return Settings(
            repo_dir=Path("/tmp/x"),
            db_path=Path("/tmp/x/index.db"),
            cache_dir=Path("/tmp/x/cache"),
        )

    def test_all_flags_applied(self) -> None:
        args = argparse.Namespace(
            llm_url="http://h:1/v1",
            llm_model="m-llm",
            embedding_model="m-emb",
            embedding_url="http://h:2/v1",
            summary_url="http://h:3/v1",
            summary_model="m-sum",
            workers=7,
            max_cochange_files=9,
            max_ram_mb=1024,
            min_free_ram_mb=512,
        )
        s = cli._apply_cli_overrides(self._settings(), args)
        self.assertEqual(s.llm_base_url, "http://h:1/v1")
        self.assertEqual(s.llm_model, "m-llm")
        self.assertEqual(s.embedding_model, "m-emb")
        self.assertEqual(s.embedding_url, "http://h:2/v1")
        self.assertEqual(s.summary_llm_base_url, "http://h:3/v1")
        self.assertEqual(s.summary_llm_model, "m-sum")
        self.assertEqual(s.summary_workers, 7)
        self.assertEqual(s.max_cochange_files, 9)
        self.assertEqual(s.max_ram_mb, 1024)
        self.assertEqual(s.min_free_ram_mb, 512)

    def test_missing_attributes_do_not_crash(self) -> None:
        # Namespace vide = sous-commande sans flags d'index (--summary-url, --workers…).
        s = cli._apply_cli_overrides(self._settings(), argparse.Namespace())
        self.assertIsNone(s.embedding_url)  # défauts intacts

    def test_flags_absent_keep_resolved_values(self) -> None:
        s = self._settings()
        s.embedding_url = "http://from-toml:1/v1"
        s = cli._apply_cli_overrides(s, argparse.Namespace(embedding_url=None))
        self.assertEqual(s.embedding_url, "http://from-toml:1/v1")

    def test_summarize_umbrella_enables_commit_messages(self) -> None:
        # « --summarize couvre tout » : le drapeau ombrelle active toutes les
        # phases LLM optionnelles de l'index (résumés + messages de commit).
        s = self._settings()
        s = cli._apply_cli_overrides(s, argparse.Namespace(summarize=True))
        self.assertTrue(s.index_summarize)
        self.assertTrue(s.index_generate_commit_messages)

    def test_summarize_absent_keeps_toml_granular(self) -> None:
        # Sans le drapeau CLI, le toml conserve son contrôle fin unitaire.
        s = self._settings()
        s.index_summarize = True
        s.index_generate_commit_messages = False
        s = cli._apply_cli_overrides(s, argparse.Namespace())
        self.assertTrue(s.index_summarize)
        self.assertFalse(s.index_generate_commit_messages)

    def test_extreme_values_clamped(self) -> None:
        args = argparse.Namespace(workers=0, max_cochange_files=1)
        s = cli._apply_cli_overrides(self._settings(), args)
        self.assertEqual(s.summary_workers, 1)
        self.assertEqual(s.max_cochange_files, 2)

    def test_empty_string_flag_does_not_override(self) -> None:
        s = self._settings()
        s.embedding_url = "http://from-toml:1/v1"
        s = cli._apply_cli_overrides(s, argparse.Namespace(embedding_url=""))
        self.assertEqual(s.embedding_url, "http://from-toml:1/v1")


class TestSubcommandWiring(HermeticEmbeddingsMixin, unittest.TestCase):
    """Intégration : chaque sous-commande consomme réellement les flags."""

    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.db = self.repo / ".iacorrect" / "index.db"
        patcher = mock.patch.dict(
            os.environ,
            {
                "IACORRECT_ROOT": str(self.tmp),
                "IACORRECT_CONFIG": "",
                "EMBEDDING_URL": "",
                "LLM_BASE_URL": _DEAD_EMBED,
                "SUMMARY_LLM_BASE_URL": _DEAD_EMBED,
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _base(self) -> list[str]:
        return ["--repo", str(self.repo), "--db", str(self.db)]

    def test_search_consumes_embedding_url_flag(self) -> None:
        # Index factice (identité modèle local) + --embedding-url distant :
        # la garde d'identité (P0-2) doit citer l'identité distante → preuve que
        # le flag a été consommé (avant P1-6 il était silencieusement ignoré).
        _make_index(self.db, self.repo)
        code, _, err = _run_cli(
            [
                "search",
                *self._base(),
                "--embedding-url",
                _DEAD_EMBED,
                "--no-reindex",
                "requête test",
            ]
        )
        self.assertEqual(code, 1)
        self.assertIn(_REMOTE_IDENTITY, err)

    def test_analyze_consumes_embedding_url_flag(self) -> None:
        _make_index(self.db, self.repo)
        code, _, err = _run_cli(
            ["analyze", *self._base(), "--embedding-url", _DEAD_EMBED, "bug de refresh"]
        )
        self.assertEqual(code, 1)
        self.assertIn(_REMOTE_IDENTITY, err)

    def test_doctor_reports_embedding_url_flag(self) -> None:
        # doctor doit sonder l'URL passée en flag (pas seulement celle de la
        # configuration persistée) : « config explicite » + URL morte visible.
        _make_index(self.db, self.repo)
        code, out, _ = _run_cli(["doctor", *self._base(), "--embedding-url", _DEAD_EMBED, "--json"])
        self.assertEqual(code, 1)  # index présent + backend INJOIGNABLE → FAIL
        report = json.loads(out)
        emb = [c for c in report["checks"] if c["title"] == "Embeddings"]
        self.assertTrue(emb)
        self.assertIn("config explicite", emb[0]["detail"])
        self.assertIn(_DEAD_EMBED, emb[0]["detail"])
        self.assertIn("INJOIGNABLE", emb[0]["detail"])

    def test_embedding_url_flag_is_validated(self) -> None:
        # Contrairement à l'état avant P1-6, --embedding-url passe par _http_url.
        code, _, err = _run_cli(["search", *self._base(), "--embedding-url", "pasuneurl", "q"])
        self.assertEqual(code, 2)
        self.assertIn("URL invalide", err)


if __name__ == "__main__":
    unittest.main()
