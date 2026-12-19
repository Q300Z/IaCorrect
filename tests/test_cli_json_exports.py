"""Lot D : export machine ``--json`` pour benchmark/compare (zéro rupture).

Le tableau texte reste le défaut ; ``--json`` exporte le résultat complet
(de ``run_benchmark`` / ``run_comparison``) en JSON. Tests d'introspection
du parser + appels ``main()`` avec ``run_benchmark``/``run_comparison``
bouchonnés : aucun subprocess, aucun réseau, aucun LLM.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

from iacorrect.cli import build_parser, main
from iacorrect.cli import commands as cli_commands

_METRICS = {
    "llm_calls": 2,
    "tool_calls": 1,
    "prompt_tokens": 100,
    "cached_tokens": 10,
    "completion_tokens": 50,
    "peak_prompt_tokens": 80,
    "total_tokens": 150,
    "elapsed_s": 1.5,
}

_FAKE_BENCH = {
    "cases_count": 2,
    "cochange_leak_free": True,
    "notes": "cibles sans fuite",
    "sample_cases": [],
    "modes": {
        "hybrid_graph": {
            "recall_at_5": 0.5,
            "recall_at_10": 0.75,
            "recall_at_20": 1.0,
            "precision_at_5": 0.4,
            "precision_at_10": 0.3,
            "any_hit_at_10": 0.8,
            "mrr": 0.6,
            "avg_ms": 12.3,
        },
    },
}

_FAKE_COMPARE = {
    "tickets": [
        {
            "id": "T1",
            "title": "ticket de démo",
            "indexed": {
                "hits": 2,
                "targets": 3,
                "fact_hits": 1,
                "fact_total": 2,
                "metrics": _METRICS,
                "pass1": {},
                "candidates": [],
                "tool_trace": [],
                "diagnosis": "diag indexed",
            },
            "unindexed": {
                "hits": 1,
                "targets": 3,
                "fact_hits": 0,
                "fact_total": 2,
                "metrics": _METRICS,
                "files_read": [],
                "tool_trace": [],
                "diagnosis": "diag unindexed",
            },
        },
    ],
    "totals": {
        "indexed": dict(_METRICS, hits=2, targets=3, fact_hits=1, fact_total=2),
        "unindexed": dict(_METRICS, hits=1, targets=3, fact_hits=0, fact_total=2),
    },
}


def _run(argv: list[str]) -> tuple[int, str]:
    """Run cli.main() with patched argv, returning (exit_code, stdout)."""
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["iacorrect", *argv]), redirect_stdout(out):
        try:
            main()
        except SystemExit as exc:
            return (exc.code if isinstance(exc.code, int) else 1), out.getvalue()
    return 0, out.getvalue()


def _subparsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    sub_action = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    return dict(sub_action.choices)


class TestJsonFlagDeclared(unittest.TestCase):
    def test_benchmark_and_compare_declare_json(self) -> None:
        subparsers = _subparsers(build_parser())
        for name in ("benchmark", "compare"):
            with self.subTest(command=name):
                dests = {action.dest for action in subparsers[name]._actions}
                self.assertIn("json", dests)
                self.assertFalse(subparsers[name].get_default("json"))


class TestBenchmarkJson(unittest.TestCase):
    def test_json_output(self) -> None:
        fake = mock.Mock(return_value=_FAKE_BENCH)
        with mock.patch.object(cli_commands, "run_benchmark", fake):
            code, out = _run(["benchmark", "--json", "--limit", "7"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["cases_count"], 2)
        self.assertIn("hybrid_graph", payload["modes"])
        self.assertTrue(payload["cochange_leak_free"])
        self.assertEqual(fake.call_args.kwargs.get("limit"), 7)

    def test_text_table_remains_default(self) -> None:
        with mock.patch.object(cli_commands, "run_benchmark", return_value=_FAKE_BENCH):
            code, out = _run(["benchmark"])
        self.assertEqual(code, 0)
        with self.assertRaises(json.JSONDecodeError):
            json.loads(out)
        self.assertIn("Mode", out)
        self.assertIn("hybrid_graph", out)


class TestCompareJson(unittest.TestCase):
    def test_json_output(self) -> None:
        fake = mock.Mock(return_value=_FAKE_COMPARE)
        with mock.patch.object(cli_commands, "run_comparison", fake):
            code, out = _run(["compare", "--json", "--max-turns", "5"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["tickets"][0]["id"], "T1")
        self.assertEqual(payload["tickets"][0]["indexed"]["diagnosis"], "diag indexed")
        self.assertEqual(fake.call_args.kwargs.get("max_turns"), 5)

    def test_text_table_remains_default(self) -> None:
        with mock.patch.object(cli_commands, "run_comparison", return_value=_FAKE_COMPARE):
            code, out = _run(["compare"])
        self.assertEqual(code, 0)
        with self.assertRaises(json.JSONDecodeError):
            json.loads(out)
        self.assertIn("Ticket", out)
        self.assertIn("TOTAL", out)


if __name__ == "__main__":
    unittest.main()