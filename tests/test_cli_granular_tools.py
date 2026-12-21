"""Lot P2-10 : outils granulaires MCP/OpenCode 100 % SQL — sous-commandes CLI
``find-references``, ``find-implementations``, ``skeleton``, ``ui-strings``.

Objectif terrain : donner aux agents une surface fine et instantanée (aucun
embedder, aucun LLM) pour ne plus retomber sur grep ou la lecture de gros
fichiers. Ces tests exercent les handlers de bout en bout via ``cli.main()``
sur un index factice minimal (schéma réel, lignes insérées directement).

Zéro rupture : commandes nouvelles, aucune existante modifiée ; la spec
d'arguments partagée (``tool-spec.json``) est vérifiée séparément par
``tests/test_tool_spec.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_doctor import _run_cli

from iacorrect.cli import build_parser
from iacorrect.db import connect, init_schema

GRANULAR_COMMANDS = ("find-references", "find-implementations", "skeleton", "ui-strings")


def _make_fixture_index(db_path: Path) -> None:
    """Index minimal : 1 symbole FTS, 1 relation de type, 2 chaînes UI."""
    conn = connect(db_path)
    try:
        init_schema(conn, 4)
        conn.execute(
            "INSERT INTO files(path, content_hash, language, file_role, package_name, "
            "class_skeleton) VALUES (?, 'h', 'java', 'code', 'com.app', ?)",
            (
                "src/main/AuthService.java",
                "class AuthService {\n  void op1();\n  void op2();\n}",
            ),
        )
        conn.execute(
            "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, "
            "doc, body_preview, start_line, end_line, content_hash) "
            "VALUES (1, ?, 'AuthService', 'op1', 'method', 'void op1()', '', 'void op1()', 1, 10, 'h1')",
            ("src/main/AuthService.java",),
        )
        conn.execute(
            "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, "
            "doc, body_preview, tokens) VALUES (1, ?, 'AuthService', 'op1', 'void op1()', "
            "'', 'void op1()', 'op1 authservice java')",
            ("src/main/AuthService.java",),
        )
        conn.execute(
            "INSERT INTO type_relations(file_path, source_class, relation, target_type, "
            "target_fqn, source_method, line_start) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "src/main/StripeGateway.java",
                "StripeGateway",
                "implements",
                "PaymentGateway",
                "com.app.PaymentGateway",
                "",
                5,
            ),
        )
        conn.execute(
            "INSERT INTO ui_strings(file_path, line, kind, key, text) "
            "VALUES (?, ?, ?, ?, ?)",
            ("src/main/i18n/fr.properties", 3, "label", "login.title", "Connexion"),
        )
        conn.execute(
            "INSERT INTO ui_strings(file_path, line, kind, key, text) "
            "VALUES (?, ?, ?, ?, ?)",
            ("src/main/i18n/fr.properties", 8, "message", "login.error", "Identifiants invalides"),
        )
        conn.commit()
    finally:
        conn.close()


class TestGranularSubcommandsRegistered(unittest.TestCase):
    def test_subcommands_exist_with_positionals(self) -> None:
        parser = build_parser()
        action = next(
            a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        for cmd in GRANULAR_COMMANDS:
            with self.subTest(command=cmd):
                self.assertIn(cmd, action.choices)
                subparser = action.choices[cmd]
                positionals = [a.dest for a in subparser._actions if not a.option_strings]
                self.assertEqual(len(positionals), 1, f"{cmd} : un positionnel attendu")
                flags = {s for a in subparser._actions for s in a.option_strings}
                self.assertIn("--json", flags)


class TestGranularHandlers(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.db = self.root / "scope.db"
        _make_fixture_index(self.db)
        patcher = mock.patch.dict(
            os.environ,
            {"IACORRECT_ROOT": str(self.root), "IACORRECT_CONFIG": ""},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        return _run_cli([*argv, "--db", str(self.db)])

    # --- find-references -----------------------------------------------------

    def test_find_references_json(self) -> None:
        code, out, _err = self._run(["find-references", "op1", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["file_path"], "src/main/AuthService.java")
        self.assertEqual(rows[0]["parent_name"], "AuthService")
        self.assertEqual(rows[0]["name"], "op1")
        self.assertEqual(rows[0]["start_line"], 1)

    def test_find_references_text_and_limit(self) -> None:
        code, out, _err = self._run(["find-references", "op1", "--limit", "5"])
        self.assertEqual(code, 0)
        self.assertIn("src/main/AuthService.java:1-10", out)
        self.assertIn("AuthService.op1", out)

    def test_find_references_no_match(self) -> None:
        code, out, _err = self._run(["find-references", "zzz-inexistant", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])

    # --- find-implementations ------------------------------------------------

    def test_find_implementations_json(self) -> None:
        code, out, _err = self._run(["find-implementations", "PaymentGateway", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_class"], "StripeGateway")
        self.assertEqual(rows[0]["relation"], "implements")
        self.assertEqual(rows[0]["target_type"], "PaymentGateway")

    def test_find_implementations_short_name_match(self) -> None:
        # Un FQN complet doit matcher via le nom court (split(".")[-1]).
        code, out, _err = self._run(
            ["find-implementations", "com.app.PaymentGateway", "--json"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 1)

    def test_find_implementations_text(self) -> None:
        code, out, _err = self._run(["find-implementations", "PaymentGateway"])
        self.assertEqual(code, 0)
        self.assertIn("src/main/StripeGateway.java", out)
        self.assertIn("StripeGateway implements PaymentGateway", out)

    # --- skeleton --------------------------------------------------------------

    def test_skeleton_text(self) -> None:
        code, out, _err = self._run(["skeleton", "src/main/AuthService.java"])
        self.assertEqual(code, 0)
        self.assertIn("class AuthService {", out)
        self.assertIn("void op1();", out)

    def test_skeleton_json(self) -> None:
        code, out, _err = self._run(["skeleton", "src/main/AuthService.java", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["file"], "src/main/AuthService.java")
        self.assertIn("class AuthService", payload["skeleton"])

    def test_skeleton_unknown_file_errors_actionably(self) -> None:
        code, _out, err = self._run(["skeleton", "src/introuvable.java"])
        self.assertEqual(code, 1)
        self.assertIn("aucun squelette indexé", err)

    # --- ui-strings -------------------------------------------------------------

    def test_ui_strings_json(self) -> None:
        code, out, _err = self._run(["ui-strings", "Connexion", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "login.title")
        self.assertEqual(rows[0]["text"], "Connexion")

    def test_ui_strings_key_match(self) -> None:
        code, out, _err = self._run(["ui-strings", "login.error", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "Identifiants invalides")

    def test_ui_strings_file_filter_and_limit(self) -> None:
        code, out, _err = self._run(
            ["ui-strings", "login", "--file", "src/main/i18n/fr.properties", "--limit", "1", "--json"]
        )
        self.assertEqual(code, 0)
        rows = json.loads(out)
        self.assertEqual(len(rows), 1)

    def test_ui_strings_text_output(self) -> None:
        code, out, _err = self._run(["ui-strings", "Connexion"])
        self.assertEqual(code, 0)
        self.assertIn("src/main/i18n/fr.properties:3", out)
        self.assertIn("Connexion", out)

    def test_ui_strings_no_match(self) -> None:
        code, out, _err = self._run(["ui-strings", "zzz-absent", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])


if __name__ == "__main__":
    unittest.main()