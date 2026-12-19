"""Lot « TOML tuning » : tous les réglages persistants des sous-commandes.

Chaque drapeau CLI de réglage a désormais son équivalent dans ``iacorrect.toml``
(extensions de ``[index]`` + nouvelles sections ``[search]`` / ``[analyze]`` /
``[query]``), avec la priorité habituelle CLI > toml > défaut.

Verrouillé ici (tests légers : parser + helpers d'override + commandes
``config``, aucun handler lourd, aucune sonde réseau) :
- les défauts parser des drapeaux adossés au toml valent ``None`` (non posé),
  afin que la valeur toml/Settings soit préservée ;
- ``WorkspaceConfig.from_toml`` parse les nouvelles clés ; valeur invalide →
  ``ValueError`` explicite avec le contexte ``[section].clé`` ;
- ``Settings.from_toml`` et ``settings_for_project`` propagent les valeurs ;
- ``_apply_cli_overrides`` / ``_apply_search_overrides`` /
  ``_apply_analyze_overrides`` : un drapeau explicite prime, ``None`` préserve ;
- ``config validate`` accepte les nouvelles sections/clés ;
- ``config show`` affiche les nouvelles lignes avec leur origine.

Hermeticité : détection GPU désactivée (helper partagé), toml fabriqués dans
des répertoires temporaires, aucune instanciation d'embedder.
"""

from __future__ import annotations

import argparse
import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin
from test_doctor import _run_cli

from iacorrect.cli.parsers import build_parser
from iacorrect.cli.support import (
    _apply_analyze_overrides,
    _apply_cli_overrides,
    _apply_search_overrides,
)
from iacorrect.config import Settings, WorkspaceConfig

_BASE_TOML = """\
[llm]
base_url = "http://toml-host:1111/v1"
model = "toml-model"

[projects.demo]
path = "."
"""

_TUNING_TOML = _BASE_TOML + """\
[index]
summarize = true
max_summaries = 25
generate_commit_messages = true
max_commit_messages = 7
assume_yes = true
max_cochange_files = 4

[search]
mode = "fts"
top = 3
scope = "src/main/java"
min_sim = 0.45
include_tests = true
include_docs = true
no_reindex = true

[analyze]
top = 5
max_tool_turns = 2

[query]
max_rows = 9
"""


class _TuningTestBase(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.toml = self.repo / "iacorrect.toml"

    def _write(self, content: str) -> Path:
        self.toml.write_text(content, encoding="utf-8")
        return self.toml


# ------------------------------------------------------- parser : défaut None


class TestParserDefaults(_TuningTestBase):
    def test_toml_backed_flags_default_to_none(self) -> None:
        """Un drapeau non posé vaut None → la valeur toml/Settings prime."""
        parser = build_parser()
        idx = parser.parse_args(["index"])
        for attr in (
            "summarize",
            "max_summaries",
            "generate_commit_messages",
            "max_commit_messages",
            "yes",
        ):
            self.assertIsNone(getattr(idx, attr), f"index --{attr}")
        search = parser.parse_args(["search", "q"])
        for attr in (
            "mode",
            "top",
            "include_tests",
            "include_docs",
            "all_roles",
            "no_reindex",
            "scope",
            "min_sim",
        ):
            self.assertIsNone(getattr(search, attr), f"search --{attr}")
        analyze = parser.parse_args(["analyze", "q"])
        self.assertIsNone(analyze.top)
        self.assertIsNone(analyze.max_tool_turns)
        query = parser.parse_args(["query", "--sql", "SELECT 1"])
        self.assertIsNone(query.max_rows)

    def test_explicit_flags_still_parsed(self) -> None:
        parser = build_parser()
        idx = parser.parse_args(
            ["index", "--summarize", "-y", "--max-summaries", "5",
             "--max-commit-messages", "2", "--generate-commit-messages"]
        )
        self.assertTrue(idx.summarize)
        self.assertTrue(idx.yes)
        self.assertEqual(idx.max_summaries, 5)
        self.assertEqual(idx.max_commit_messages, 2)
        self.assertTrue(idx.generate_commit_messages)
        search = parser.parse_args(
            ["search", "q", "--mode", "fts", "--top", "3", "--no-reindex",
             "--include-tests", "--include-docs", "--min-sim", "0.5",
             "--scope", "src"]
        )
        self.assertEqual(search.mode, "fts")
        self.assertEqual(search.top, 3)
        self.assertTrue(search.no_reindex)
        self.assertTrue(search.include_tests)
        self.assertTrue(search.include_docs)
        self.assertEqual(search.min_sim, 0.5)
        self.assertEqual(search.scope, "src")
        # Lot E : --all-roles ≡ --include-tests --include-docs ; --reindex
        # force le refresh ponctuel (annule le défaut no-reindex).
        all_roles = parser.parse_args(["search", "q", "--all-roles"])
        self.assertTrue(all_roles.all_roles)
        reindex = parser.parse_args(["search", "q", "--reindex"])
        self.assertTrue(reindex.reindex)


# ------------------------------------------------- parsing toml + propagation


class TestTomlParsing(_TuningTestBase):
    def test_workspace_config_parses_tuning_keys(self) -> None:
        path = self._write(_TUNING_TOML)
        ws = WorkspaceConfig.from_toml(path)
        self.assertTrue(ws.index_summarize)
        self.assertEqual(ws.index_max_summaries, 25)
        self.assertTrue(ws.index_generate_commit_messages)
        self.assertEqual(ws.index_max_commit_messages, 7)
        self.assertTrue(ws.index_assume_yes)
        self.assertEqual(ws.max_cochange_files, 4)
        self.assertEqual(ws.search_mode, "fts")
        self.assertEqual(ws.search_top, 3)
        self.assertEqual(ws.search_scope, "src/main/java")
        self.assertEqual(ws.search_min_sim, 0.45)
        self.assertTrue(ws.search_include_tests)
        self.assertTrue(ws.search_include_docs)
        self.assertTrue(ws.search_no_reindex)
        self.assertEqual(ws.analyze_top, 5)
        self.assertEqual(ws.analyze_max_tool_turns, 2)
        self.assertEqual(ws.query_max_rows, 9)

    def test_defaults_when_keys_absent(self) -> None:
        path = self._write(_BASE_TOML)
        ws = WorkspaceConfig.from_toml(path)
        self.assertFalse(ws.index_summarize)
        self.assertEqual(ws.index_max_summaries, 60)
        self.assertEqual(ws.search_mode, "hybrid_graph")
        self.assertEqual(ws.search_top, 10)
        self.assertIsNone(ws.search_scope)
        self.assertIsNone(ws.search_min_sim)
        self.assertEqual(ws.analyze_top, 12)
        self.assertEqual(ws.analyze_max_tool_turns, 3)
        self.assertEqual(ws.query_max_rows, 100)
        self.assertEqual(ws.max_cochange_files, 15)

    def test_settings_from_toml_propagates(self) -> None:
        path = self._write(_TUNING_TOML)
        s = Settings.from_toml(path)
        self.assertTrue(s.index_summarize)
        self.assertEqual(s.index_max_summaries, 25)
        self.assertEqual(s.search_mode, "fts")
        self.assertEqual(s.search_top, 3)
        self.assertEqual(s.analyze_top, 5)
        self.assertEqual(s.query_max_rows, 9)

    def test_settings_for_project_propagates(self) -> None:
        path = self._write(_TUNING_TOML)
        ws = WorkspaceConfig.from_toml(path)
        s = ws.settings_for_project("demo")
        self.assertTrue(s.index_summarize)
        self.assertEqual(s.search_top, 3)
        self.assertTrue(s.search_no_reindex)
        self.assertEqual(s.analyze_max_tool_turns, 2)
        self.assertEqual(s.query_max_rows, 9)


class TestTomlValidation(_TuningTestBase):
    def _expect_error(self, content: str, needle: str) -> None:
        path = self._write(content)
        with self.assertRaises(ValueError) as ctx:
            WorkspaceConfig.from_toml(path)
        self.assertIn(needle, str(ctx.exception))

    def test_bad_bool_rejected(self) -> None:
        self._expect_error(
            _BASE_TOML + "\n[index]\nsummarize = \"vrai\"\n", "[index].summarize"
        )

    def test_out_of_range_int_rejected(self) -> None:
        self._expect_error(
            _BASE_TOML + "\n[index]\nmax_summaries = 999999\n", "[index].max_summaries"
        )
        self._expect_error(
            _BASE_TOML + "\n[search]\ntop = 0\n", "[search].top"
        )
        self._expect_error(
            _BASE_TOML + "\n[analyze]\nmax_tool_turns = 50\n", "[analyze].max_tool_turns"
        )

    def test_bad_search_mode_rejected(self) -> None:
        self._expect_error(_BASE_TOML + "\n[search]\nmode = \"magic\"\n", "[search].mode")

    def test_bad_min_sim_rejected(self) -> None:
        self._expect_error(_BASE_TOML + "\n[search]\nmin_sim = 1.5\n", "[search].min_sim")

    def test_bool_not_accepted_as_int(self) -> None:
        # isinstance(True, int) est vrai en Python : le garde explicit le rejette.
        self._expect_error(
            _BASE_TOML + "\n[query]\nmax_rows = true\n", "[query].max_rows"
        )


# --------------------------------------------- priorité CLI > toml > défaut


class TestCliOverrides(_TuningTestBase):
    def _settings(self) -> Settings:
        return Settings(
            index_summarize=True,
            index_max_summaries=25,
            index_generate_commit_messages=True,
            index_max_commit_messages=7,
            index_assume_yes=True,
            search_mode="fts",
            search_top=3,
            search_scope="src",
            search_min_sim=0.45,
            search_include_tests=True,
            search_no_reindex=True,
            analyze_top=5,
            analyze_max_tool_turns=2,
            query_max_rows=9,
        )

    def test_none_flags_preserve_toml_values(self) -> None:
        s = self._settings()
        args = argparse.Namespace()  # aucun attribut → tout vaut None via getattr
        _apply_cli_overrides(s, args)
        _apply_search_overrides(s, args)
        _apply_analyze_overrides(s, args)
        self.assertTrue(s.index_summarize)
        self.assertEqual(s.index_max_summaries, 25)
        self.assertEqual(s.search_mode, "fts")
        self.assertEqual(s.search_top, 3)
        self.assertEqual(s.analyze_top, 5)

    def test_explicit_cli_flags_override(self) -> None:
        s = self._settings()
        args = argparse.Namespace(
            summarize=False,
            max_summaries=1,
            generate_commit_messages=False,
            max_commit_messages=0,
            yes=False,
            mode="vector",
            top=50,
            scope="test",
            min_sim=0.9,
            include_tests=False,
            include_docs=False,
            no_reindex=False,
            max_tool_turns=10,
        )
        _apply_cli_overrides(s, args)
        _apply_search_overrides(s, args)
        _apply_analyze_overrides(s, args)
        self.assertFalse(s.index_summarize)
        self.assertEqual(s.index_max_summaries, 1)
        self.assertFalse(s.index_generate_commit_messages)
        self.assertEqual(s.index_max_commit_messages, 0)
        self.assertFalse(s.index_assume_yes)
        self.assertEqual(s.search_mode, "vector")
        self.assertEqual(s.search_top, 50)
        self.assertEqual(s.search_scope, "test")
        self.assertEqual(s.search_min_sim, 0.9)
        self.assertFalse(s.search_include_tests)
        self.assertFalse(s.search_include_docs)
        self.assertFalse(s.search_no_reindex)
        self.assertEqual(s.analyze_max_tool_turns, 10)

    def test_all_roles_flag_forces_both_roles(self) -> None:
        """Lot E : --all-roles pose include_tests + include_docs, primant sur
        des valeurs toml contraires."""
        s = self._settings()
        s.search_include_tests = False
        s.search_include_docs = False
        args = argparse.Namespace(all_roles=True)
        _apply_search_overrides(s, args)
        self.assertTrue(s.search_include_tests)
        self.assertTrue(s.search_include_docs)

    def test_reindex_flag_overrides_toml_and_no_reindex(self) -> None:
        """Lot E : --reindex force le refresh ponctuel ; il prime sur
        --no-reindex et sur le toml ([search].no_reindex = true)."""
        s = self._settings()  # search_no_reindex=True (défaut/toml)
        args = argparse.Namespace(no_reindex=True, reindex=True)
        _apply_search_overrides(s, args)
        self.assertFalse(s.search_no_reindex)

    def test_query_max_rows_override_inline(self) -> None:
        # Le handler query n'appelle pas _apply_cli_overrides (drapeaux
        # d'inférence avertis ignorés) : l'override est fait inline dans le
        # handler. On vérifie ici le contrat des valeurs.
        s = self._settings()
        args = argparse.Namespace(max_rows=42)
        if getattr(args, "max_rows", None) is not None:
            s.query_max_rows = args.max_rows
        self.assertEqual(s.query_max_rows, 42)


# -------------------------------------------------- config validate / show


class TestConfigCommands(_TuningTestBase):
    def test_validate_accepts_tuning_sections(self) -> None:
        self._write(_TUNING_TOML)
        code, out, err = _run_cli(["config", "validate", "--config", str(self.toml)])
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("Clé inconnue [index].summarize", out)
        self.assertNotIn("Section inconnue [search]", out)
        self.assertNotIn("Section inconnue [analyze]", out)
        self.assertNotIn("Section inconnue [query]", out)

    def test_validate_reports_invalid_tuning_value(self) -> None:
        self._write(_BASE_TOML + "\n[search]\nmode = \"magic\"\n")
        code, out, err = _run_cli(["config", "validate", "--config", str(self.toml)])
        self.assertEqual(code, 1, out + err)
        self.assertIn("Configuration illisible", out)

    def test_show_displays_tuning_rows_with_origin(self) -> None:
        self._write(_TUNING_TOML)
        code, out, err = _run_cli(["config", "show", "--config", str(self.toml)])
        self.assertEqual(code, 0, out + err)
        self.assertIn("Réglages — search : top", out)
        self.assertIn("iacorrect.toml", out)
        self.assertIn("Réglages — query : max_rows", out)
        self.assertIn("Réglages — analyze : max_tool_turns", out)
        self.assertIn("Réglages — index : confirmation masquée", out)


if __name__ == "__main__":
    unittest.main()