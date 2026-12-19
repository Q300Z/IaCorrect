"""CLI feedback: explicit, actionable errors instead of raw tracebacks."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import ClassVar
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect import cli


def _run_main(argv: list[str]) -> tuple[int, str]:
    """Run cli.main() with patched argv, returning (exit_code, stderr)."""
    err = io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, err.getvalue()
    return 0, err.getvalue()


def _run_main_full(argv: list[str]) -> tuple[int, str, str]:
    """Run cli.main() with patched argv, returning (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, out.getvalue(), err.getvalue()
    return 0, out.getvalue(), err.getvalue()


class TestCliFeedback(unittest.TestCase):
    def test_stats_missing_index_explicit_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, err = _run_main(["stats", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertIn(str(missing), err)
            self.assertIn("iacorrect index", err)
            self.assertNotIn("Traceback", err)

    def test_search_missing_index_fails_before_model_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, err = _run_main(["search", "anything", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertNotIn("Traceback", err)

    def test_analyze_missing_index_explicit_message(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, err = _run_main(["analyze", "bug", "--repo", td, "--db", str(missing)])
            self.assertEqual(code, 1)
            self.assertIn("Index introuvable", err)
            self.assertNotIn("Traceback", err)

    def test_corrupt_db_clean_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "corrupt.db"
            bad.write_bytes(b"not a sqlite database at all" * 16)
            code, err = _run_main(["stats", "--repo", td, "--db", str(bad)])
            self.assertEqual(code, 1)
            self.assertIn("Erreur SQLite", err)
            self.assertNotIn("Traceback", err)

    def test_unknown_project_lists_available(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml = Path(td) / "iacorrect.toml"
            toml.write_text('[projects.mineur]\npath = "."\n', encoding="utf-8")
            code, err = _run_main(["stats", "--config", str(toml), "--project", "inexistant"])
            self.assertEqual(code, 1)
            self.assertIn("Projet inconnu", err)
            self.assertIn("inexistant", err)
            self.assertIn("mineur", err)
            self.assertNotIn("Traceback", err)

    def test_top_out_of_range_rejected(self) -> None:
        code, err = _run_main(["search", "foo", "--top", "0"])
        self.assertEqual(code, 2)  # argparse error
        self.assertIn("entre 1 et 200", err)

    def test_top_non_integer_rejected(self) -> None:
        code, err = _run_main(["search", "foo", "--top", "abc"])
        self.assertEqual(code, 2)
        self.assertIn("entier", err)

    def test_llm_url_invalid_rejected(self) -> None:
        code, err = _run_main(["analyze", "bug", "--llm-url", "notaurl"])
        self.assertEqual(code, 2)
        self.assertIn("URL invalide", err)
        self.assertIn("http://localhost:11434/v1", err)

    def test_missing_repo_dir_rejected(self) -> None:
        code, err = _run_main(["stats", "--repo", "/definitively/missing/repo"])
        self.assertEqual(code, 1)
        self.assertIn("Répertoire de dépôt introuvable", err)
        self.assertNotIn("Traceback", err)

    def test_missing_config_rejected(self) -> None:
        code, err = _run_main(["stats", "--config", "/definitively/missing.toml"])
        self.assertEqual(code, 1)
        self.assertIn("Fichier de configuration introuvable", err)

    def test_db_parent_missing_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, err = _run_main(["stats", "--db", str(Path(td) / "nope" / "index.db")])
            self.assertEqual(code, 1)
            self.assertIn("Répertoire du fichier index introuvable", err)

    def test_invalid_toml_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.toml"
            bad.write_text("[projects\nbroken = ", encoding="utf-8")
            code, err = _run_main(["stats", "--config", str(bad)])
            self.assertEqual(code, 1)
            self.assertIn("TOML invalide", err)
            self.assertNotIn("Traceback", err)


class TestIgnoredInferenceFlags(HermeticEmbeddingsMixin, unittest.TestCase):
    """P1 : `stats`/`query` n'infèrent rien — les flags d'inférence acceptés
    par le parser commun y sont ignorés silencieusement ; on avertit (stderr)
    sans changer le code de sortie (zéro rupture)."""

    def setUp(self) -> None:
        super().setUp()  # HermeticEmbeddingsMixin : détection auto GPU désactivée

    def test_stats_warns_on_ignored_llm_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, _out, err = _run_main_full(
                [
                    "stats",
                    "--repo",
                    td,
                    "--db",
                    str(missing),
                    "--llm-url",
                    "http://localhost:1/v1",
                ]
            )
        self.assertEqual(code, 1)  # index manquant : comportement inchangé
        self.assertIn("--llm-url ignoré", err)
        self.assertIn("'stats'", err)
        self.assertIn("Index introuvable", err)  # message historique préservé

    def test_query_warns_on_ignored_embedding_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, _out, err = _run_main_full(
                [
                    "query",
                    "--repo",
                    td,
                    "--db",
                    str(missing),
                    "--sql",
                    "SELECT 1",
                    "--embedding-model",
                    "jinaai/jina-embeddings-v2-base-code",
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("--embedding-model ignoré", err)
        self.assertIn("'query'", err)

    def test_multiple_ignored_flags_listed_together(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, _out, err = _run_main_full(
                [
                    "stats",
                    "--repo",
                    td,
                    "--db",
                    str(missing),
                    "--llm-model",
                    "qwen4:32b",
                    "--max-ram-mb",
                    "2048",
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("--llm-model --max-ram-mb ignoré(s)", err)

    def test_no_warning_without_inference_flags(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "index.db"
            code, _out, err = _run_main_full(["stats", "--repo", td, "--db", str(missing)])
        self.assertEqual(code, 1)
        self.assertNotIn("Avertissement", err)


class TestAnalyzeJson(HermeticEmbeddingsMixin, unittest.TestCase):
    """P1 : `analyze --json` émet l'analyse complète en JSON machine ; sans
    --json, le rapport texte historique est préservé (zéro rupture).

    Hermeticité : ``analyze_issue`` et ``_require_index`` bouchonnés — aucun
    LLM, aucun modèle d'embedding, aucun conteneur.
    """

    _FAKE_RES: ClassVar[dict] = {
        "pass1": {"queries": ["token refresh"], "intent": "bug"},
        "candidates": [
            {
                "project": "",
                "file_path": "src/Auth.java",
                "symbol": "TokenStore.clear",
                "start_line": 10,
                "end_line": 20,
                "sources": ["hybrid_graph"],
                "score": 0.87,
            }
        ],
        "test_files": ["src/AuthTest.java"],
        "tool_trace": [{"role": "user", "content": "trace"}],
        "diagnosis": "Diagnostic complet.",
        "metrics": {"elapsed_s": 1.5, "llm_calls": 2},
    }

    def setUp(self) -> None:
        super().setUp()  # HermeticEmbeddingsMixin : sidecar GPU désactivé

    def _analyze_argv(self, td: str, *extra: str) -> list[str]:
        return [
            "analyze",
            "Le token se vide après refresh",
            "--repo",
            str(Path(td) / "repo"),
            "--db",
            str(Path(td) / "index.db"),
            *extra,
        ]

    def test_analyze_json_outputs_machine_readable_result(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "repo").mkdir()
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(
                    sys, "argv", ["iacorrect", *self._analyze_argv(td, "--json")]
                ),
                mock.patch.object(cli, "analyze_issue", return_value=dict(self._FAKE_RES)),
                mock.patch.object(cli, "_require_index"),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                cli.main()
            payload = json.loads(out.getvalue())
        self.assertEqual(payload["diagnosis"], "Diagnostic complet.")
        self.assertEqual(payload["candidates"][0]["file_path"], "src/Auth.java")
        self.assertEqual(payload["metrics"]["elapsed_s"], 1.5)
        self.assertEqual(payload["test_files"], ["src/AuthTest.java"])
        # Le rapport texte n'est pas émis en mode --json.
        self.assertNotIn("=== PASS 1", out.getvalue())

    def test_analyze_default_still_prints_text_report(self) -> None:
        # Zéro rupture : sans --json, le rapport texte historique est préservé.
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "repo").mkdir()
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(sys, "argv", ["iacorrect", *self._analyze_argv(td)]),
                mock.patch.object(cli, "analyze_issue", return_value=dict(self._FAKE_RES)),
                mock.patch.object(cli, "_require_index"),
                redirect_stdout(out),
                redirect_stderr(err),
            ):
                cli.main()
            text = out.getvalue()
        self.assertIn("=== PASS 1 (LLM Query Plan) ===", text)
        self.assertIn("=== CANDIDATES ===", text)
        self.assertIn("src/Auth.java:10-20", text)
        self.assertIn("=== PASS 2 (Diagnosis) ===", text)
        self.assertIn("Diagnostic complet.", text)


if __name__ == "__main__":
    unittest.main()
