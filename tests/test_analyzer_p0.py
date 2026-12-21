"""Lot P0 (retour terrain 2026-12) : métriques par passe, dédup d'outils,
outil ``search_ui_strings``, template de rapport Pass 2 configurable.

Zéro rupture : les clés de métriques existantes sont conservées ; le template
et ``no_code`` sont optionnels (défaut = comportement historique).
"""

from __future__ import annotations

import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import iacorrect.analyzer as analyzer_mod
from iacorrect.analyzer import _exec_pass2_tool, analyze_issue
from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.retriever import HybridRetriever

_ENV_KEYS = (
    "IACORRECT_CONFIG",
    "IACORRECT_ROOT",
    "IACORRECT_DB_PATH",
    "IACORRECT_CACHE_DIR",
)


class _FakeEmbedder:
    dim = 4

    def embed_query(self, text: str) -> list[float]:
        return [0.0, 1.0, 0.0, 0.0]

    def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        return [[0.0, 1.0, 0.0, 0.0] for _ in texts]


class _ScriptedLLM:
    """Double déterministe : Pass 1 fixe, puis un script d'appels d'outils."""

    def __init__(self, tool_script: list[list[dict]] | None = None) -> None:
        #: Pour chaque tour de chat_raw : liste des tool-calls à émettre.
        self.tool_script = tool_script or []
        self.chat_raw_calls = 0
        self.system_prompts: list[str] = []

    def chat_json(self, system, user, max_tokens=1024, disable_thinking=True, usage=None):
        if usage is not None:
            usage.add(
                {"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140}
            )
        return {
            "kind": "bug",
            "problem": "bug factice",
            "intent": "corriger",
            "exact_terms": ["op1"],
            "keywords": ["op"],
            "semantic_query": "semantic query",
            "likely_paths": ["src/main"],
        }

    def chat(
        self, system, user, max_tokens=1024, temperature=0.1, disable_thinking=False, usage=None
    ):
        return "{}"

    def chat_raw(self, messages, tools=None, max_tokens=1024, temperature=0.1, disable_thinking=True):
        self.system_prompts.append(messages[0]["content"])
        self.chat_raw_calls += 1
        if self.chat_raw_calls <= len(self.tool_script):
            calls = self.tool_script[self.chat_raw_calls - 1]
            usage_dict = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
            return {"role": "assistant", "content": "", "tool_calls": calls}, usage_dict
        usage_dict = {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55}
        return {"role": "assistant", "content": "diagnostic final"}, usage_dict


def _make_repo(root: Path) -> None:
    """Dépôt minimal indexable (fichier + symbole + FTS) pour analyze_issue."""
    conn = connect(root / "scope.db")
    init_schema(conn, 4)
    fp = "src/main/AuthService.java"
    conn.execute(
        "INSERT INTO files(path, content_hash, language, file_role, package_name) "
        "VALUES (?, 'h', 'java', 'code', 'com.app')",
        (fp,),
    )
    conn.execute(
        "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, "
        "doc, body_preview, start_line, end_line, content_hash) "
        "VALUES (1, ?, 'AuthService', 'op1', 'method', 'void op1()', '', 'void op1()', 1, 10, 'h1')",
        (fp,),
    )
    conn.commit()
    conn.close()
    (root / fp).parent.mkdir(parents=True, exist_ok=True)
    (root / fp).write_text(
        "class AuthService {\n  void op1() {}\n}\n", encoding="utf-8"
    )


def _tool_call(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


_READ_LINES_ARGS = {"file_path": "src/main/AuthService.java", "start_line": 1, "end_line": 3}


class TestPerPassMetrics(unittest.TestCase):
    """P0.2 : métriques décomposées par passe (mesurer avant d'optimiser)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_repo(self.root)
        self.settings = Settings(project_root=self.root, db_path=self.root / "scope.db")

    def test_metrics_keys_and_decomposition(self) -> None:
        llm = _ScriptedLLM()
        res = analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
        )
        m = res["metrics"]
        # Clés historiques conservées (zéro rupture).
        for key in (
            "llm_calls",
            "tool_calls",
            "prompt_tokens",
            "cached_tokens",
            "completion_tokens",
            "total_tokens",
            "peak_prompt_tokens",
            "elapsed_s",
        ):
            self.assertIn(key, m)
        # Nouvelles clés par passe.
        for key in (
            "pass1_s",
            "retrieval_s",
            "pass2_s",
            "pass1_prompt_tokens",
            "pass1_completion_tokens",
            "pass2_prompt_tokens",
            "pass2_completion_tokens",
            "tool_dedup_hits",
        ):
            self.assertIn(key, m)
            self.assertIsInstance(m[key], (int, float))
        # Décomposition cohérente avec les totaux.
        self.assertEqual(
            m["pass1_prompt_tokens"] + m["pass2_prompt_tokens"], m["prompt_tokens"]
        )
        self.assertEqual(
            m["pass1_completion_tokens"] + m["pass2_completion_tokens"],
            m["completion_tokens"],
        )
        self.assertGreater(m["pass1_prompt_tokens"], 0)
        self.assertGreaterEqual(m["pass2_prompt_tokens"], 0)
        self.assertGreaterEqual(m["pass1_s"], 0.0)
        self.assertGreaterEqual(m["retrieval_s"], 0.0)
        self.assertGreaterEqual(m["pass2_s"], 0.0)
        self.assertEqual(m["tool_dedup_hits"], 0)
        self.assertEqual(m["tool_calls"], 0)


class TestToolDeduplication(unittest.TestCase):
    """P0.1 : cache (tool_name, args) — un appel identique n'est pas réexécuté."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_repo(self.root)
        self.settings = Settings(project_root=self.root, db_path=self.root / "scope.db")

    def test_identical_tool_call_executed_once(self) -> None:
        script = [
            [_tool_call("c1", "read_lines", dict(_READ_LINES_ARGS))],
            [_tool_call("c2", "read_lines", dict(_READ_LINES_ARGS))],  # doublon
        ]
        llm = _ScriptedLLM(tool_script=script)
        orig_exec = analyzer_mod._exec_pass2_tool
        executed: list[str] = []

        def spy(name, args, backend, *a, **k):
            executed.append(name)
            return orig_exec(name, args, backend, *a, **k)

        with mock.patch.object(analyzer_mod, "_exec_pass2_tool", spy):
            res = analyze_issue(
                "bug dans op1",
                self.settings,
                top_k=5,
                max_tool_turns=3,
                embedder=_FakeEmbedder(),  # type: ignore[arg-type]
                llm=llm,  # type: ignore[arg-type]
            )

        m = res["metrics"]
        self.assertEqual(m["tool_calls"], 2)
        self.assertEqual(m["tool_dedup_hits"], 1)
        self.assertEqual(executed.count("read_lines"), 1)  # une seule exécution réelle
        trace = res["tool_trace"]
        self.assertEqual(len(trace), 2)
        self.assertNotIn("deduplicated", trace[0])
        self.assertTrue(trace[1]["deduplicated"])
        self.assertEqual(res["diagnosis"], "diagnostic final")

    def test_different_args_not_deduplicated(self) -> None:
        args_a = dict(_READ_LINES_ARGS)
        args_b = dict(_READ_LINES_ARGS, start_line=2, end_line=3)
        script = [
            [_tool_call("c1", "read_lines", args_a)],
            [_tool_call("c2", "read_lines", args_b)],
        ]
        llm = _ScriptedLLM(tool_script=script)
        res = analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            max_tool_turns=3,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
        )
        self.assertEqual(res["metrics"]["tool_dedup_hits"], 0)
        self.assertEqual(len(res["tool_trace"]), 2)


class TestSearchUiStringsTool(unittest.TestCase):
    """P0.3 : nouvel outil indexé ``search_ui_strings``."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.conn = connect(self.root / "ui.db")
        init_schema(self.conn, 4)
        self.conn.execute(
            "INSERT INTO ui_strings(file_path, line, kind, key, text) "
            "VALUES ('src/main/webapp/login.jsp', 12, 'label', 'login.title', 'Connexion')"
        )
        self.conn.commit()
        self.backend = analyzer_mod._SingleProjectBackend(
            self.conn, HybridRetriever(self.conn, _FakeEmbedder()), self.root  # type: ignore[arg-type]
        )

    def tearDown(self) -> None:
        self.conn.close()
        self._tmp.cleanup()

    def test_tool_registered(self) -> None:
        names = [t["function"]["name"] for t in analyzer_mod._PASS2_TOOLS]
        self.assertIn("search_ui_strings", names)
        self.assertEqual(len(names), len(set(names)))

    def test_search_finds_label(self) -> None:
        out = _exec_pass2_tool("search_ui_strings", {"query": "Connexion"}, self.backend)
        self.assertIn("login.jsp", out)
        self.assertIn("12", out)
        self.assertIn("login.title", out)
        self.assertIn("Connexion", out)

    def test_search_by_key(self) -> None:
        out = _exec_pass2_tool("search_ui_strings", {"query": "login"}, self.backend)
        self.assertIn("login.jsp", out)

    def test_no_match_and_missing_query(self) -> None:
        out = _exec_pass2_tool("search_ui_strings", {"query": "zzz-absent"}, self.backend)
        self.assertIn("No UI strings", out)
        out_err = _exec_pass2_tool("search_ui_strings", {}, self.backend)
        self.assertIn("required", out_err)

    def test_limit_bounded(self) -> None:
        # Le paramètre limit est borné (1..100) sans exception même en entrée bidon.
        out = _exec_pass2_tool(
            "search_ui_strings", {"query": "Connexion", "limit": 9999}, self.backend
        )
        self.assertIn("login.jsp", out)


class TestReportTemplate(unittest.TestCase):
    """P0.4 : template Pass 2 configurable + mode prose (--no-code)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_repo(self.root)
        self.settings = Settings(project_root=self.root, db_path=self.root / "scope.db")

    def test_template_replaces_builtin_sections(self) -> None:
        tpl = "## 1. Causes probables\n\n## 2. Correctifs\n\n## 3. Tests\n"
        llm = _ScriptedLLM()
        res = analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
            report_template=tpl,
        )
        system = llm.system_prompts[0]
        self.assertIn("## 1. Causes probables", system)
        self.assertIn("## 3. Tests", system)
        # Les sections intégrées sont remplacées, pas empilées.
        self.assertNotIn("Cause racine / flux concerné", system)
        self.assertEqual(res["diagnosis"], "diagnostic final")

    def test_no_code_adds_prose_constraint(self) -> None:
        llm = _ScriptedLLM()
        analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
            no_code=True,
        )
        self.assertIn("CONTRAINTE FORMAT", llm.system_prompts[0])

    def test_default_keeps_builtin_sections(self) -> None:
        llm = _ScriptedLLM()
        analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=llm,  # type: ignore[arg-type]
        )
        system = llm.system_prompts[0]
        self.assertIn("Cause racine / flux concerné", system)
        self.assertNotIn("CONTRAINTE FORMAT", system)


class TestAnalyzeConfigKeys(unittest.TestCase):
    """P0.4 : clés toml [analyze].report_template / no_code."""

    def test_from_toml_parses_new_keys(self) -> None:
        env_patch = mock.patch.dict(os.environ, {}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        for key in _ENV_KEYS:
            os.environ.pop(key, None)

        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "iacorrect.toml"
            toml_path.write_text(
                textwrap.dedent(
                    """\
                    [projects.p1]
                    vcs = "git"
                    path = "."

                    [analyze]
                    report_template = "rapport.md"
                    no_code = true
                    """
                ),
                encoding="utf-8",
            )
            settings = Settings.from_toml(toml_path=toml_path)
        self.assertEqual(settings.analyze_report_template, "rapport.md")
        self.assertTrue(settings.analyze_no_code)

    def test_defaults_unchanged(self) -> None:
        settings = Settings()
        self.assertIsNone(settings.analyze_report_template)
        self.assertFalse(settings.analyze_no_code)


class TestCliOverrides(unittest.TestCase):
    """P0.4 : --report-template / --no-code câblés dans les overrides CLI."""

    def test_flags_wired_into_settings(self) -> None:
        from iacorrect.cli.errors import CliError
        from iacorrect.cli.parsers import build_parser
        from iacorrect.cli.support import _apply_analyze_overrides

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tpl = root / "rapport.md"
            tpl.write_text("## Causes\n\n## Correctifs\n", encoding="utf-8")
            parser = build_parser()
            args = parser.parse_args(
                ["analyze", "bug", "--report-template", str(tpl), "--no-code"]
            )
            s = _apply_analyze_overrides(Settings(project_root=root), args)
            self.assertEqual(s.analyze_report_template, "## Causes\n\n## Correctifs\n")
            self.assertTrue(s.analyze_no_code)

            # Fichier introuvable → erreur CLI explicite.
            args_bad = parser.parse_args(
                ["analyze", "bug", "--report-template", str(root / "absent.md")]
            )
            with self.assertRaises(CliError):
                _apply_analyze_overrides(Settings(project_root=root), args_bad)

    def test_no_flags_keeps_toml_values(self) -> None:
        from iacorrect.cli.parsers import build_parser
        from iacorrect.cli.support import _apply_analyze_overrides

        parser = build_parser()
        args = parser.parse_args(["analyze", "bug"])
        s = Settings()
        s.analyze_report_template = "du toml"
        _apply_analyze_overrides(s, args)
        self.assertEqual(s.analyze_report_template, "du toml")
        self.assertFalse(s.analyze_no_code)


if __name__ == "__main__":
    unittest.main()
