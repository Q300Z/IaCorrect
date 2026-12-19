"""E5 : aide épurée, zéro rupture.

Les options avancées (--llm-url, --llm-model, --embedding-model,
--embedding-url, --max-ram-mb, --min-free-ram-mb) sont masquées du help par
défaut mais restent pleinement fonctionnelles ; ``--help-all`` (pré-parse dans
``main()``) les révèle. Ces tests verrouillent :

- le masquage par défaut et l'affichage en mode ``full_help`` ;
- le regroupement des options communes (groupe nommé) ;
- la découvrabilité via la note ``--help-all`` (epilog) ;
- la fonctionnalité intacte des flags masqués (parsing réel) ;
- ``main()`` avec ``--help-all``, y compris sans sous-commande et sur une
  commande à argument positionnel obligatoire (``search``).

Introspection pure + appels ``main()`` en processus (sys.argv bouchonné) :
aucun subprocess, aucun réseau, aucun conteneur.
"""

from __future__ import annotations

import argparse
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from iacorrect.cli import build_parser, main

ADVANCED_FLAGS = (
    "--llm-url",
    "--llm-model",
    "--embedding-model",
    "--embedding-url",
    "--max-ram-mb",
    "--min-free-ram-mb",
)
COMMON_SUBCOMMANDS = ("index", "stats", "doctor", "config", "query", "search", "analyze")


def _subparsers(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    sub_action = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    return dict(sub_action.choices)


class TestHelpSimplification(unittest.TestCase):
    def test_advanced_flags_hidden_by_default(self) -> None:
        subparsers = _subparsers(build_parser())
        for name in COMMON_SUBCOMMANDS:
            with self.subTest(command=name):
                text = subparsers[name].format_help()
                for flag in ADVANCED_FLAGS:
                    self.assertNotIn(flag, text)
                # Les options communes restent visibles.
                self.assertIn("--config", text)
                self.assertIn("--db", text)

    def test_advanced_flags_shown_with_full_help(self) -> None:
        sub = _subparsers(build_parser(full_help=True))["index"]
        text = sub.format_help()
        for flag in ADVANCED_FLAGS:
            self.assertIn(flag, text)

    def test_common_options_grouped(self) -> None:
        default_text = _subparsers(build_parser())["index"].format_help()
        self.assertIn("Configuration & workspace", default_text)
        full_text = _subparsers(build_parser(full_help=True))["index"].format_help()
        self.assertIn("Advanced options (LLM, embeddings, memory)", full_text)

    def test_help_all_note_is_discoverable(self) -> None:
        # Note vérifiée sur l'attribut epilog (le rendu peut la replier sur
        # plusieurs lignes, césure comprises).
        parser = build_parser()
        self.assertIn("--help-all", parser.epilog or "")
        for name in COMMON_SUBCOMMANDS:
            sub = _subparsers(parser)[name]
            with self.subTest(command=name):
                self.assertIn("--help-all", sub.epilog or "")

    def test_advanced_flags_still_functional(self) -> None:
        # Zéro rupture : les flags masqués se parsent toujours exactement pareil.
        args = build_parser().parse_args(
            [
                "index",
                "--max-ram-mb",
                "2048",
                "--min-free-ram-mb",
                "512",
                "--llm-model",
                "qwen4:32b",
                "--db",
                "/tmp/iacorrect_e5.db",
            ]
        )
        self.assertEqual(args.max_ram_mb, 2048)
        self.assertEqual(args.min_free_ram_mb, 512)
        self.assertEqual(args.llm_model, "qwen4:32b")
        self.assertEqual(args.db, Path("/tmp/iacorrect_e5.db"))


class TestHelpAllFlag(unittest.TestCase):
    def _run_main(self, argv: list[str]) -> str:
        """Exécute main(argv) avec sys.argv bouchonné ; retourne le stdout.

        Attend un SystemExit(0) (action ``-h`` d'argparse).
        """
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["iacorrect", *argv]),
            redirect_stdout(out),
            self.assertRaises(SystemExit) as ctx,
        ):
            main()
        self.assertEqual(ctx.exception.code, 0)
        return out.getvalue()

    def test_help_all_prints_full_subcommand_help(self) -> None:
        text = self._run_main(["index", "--help-all"])
        for flag in ADVANCED_FLAGS:
            self.assertIn(flag, text)
        self.assertIn("--full", text)  # options propres à index présentes aussi

    def test_help_all_without_subcommand_prints_main_help(self) -> None:
        text = self._run_main(["--help-all"])
        self.assertIn("usage: iacorrect", text)
        self.assertIn("Codebase Intelligence POC", " ".join(text.split()))

    def test_help_all_on_command_with_required_positional(self) -> None:
        # `search` exige une requête positionnelle : --help-all doit afficher
        # l'aide complète sans passer par le parsing des obligatoires.
        text = self._run_main(["search", "--help-all"])
        self.assertIn("--min-sim", text)
        for flag in ADVANCED_FLAGS:
            self.assertIn(flag, text)

    def test_default_help_stays_slim(self) -> None:
        text = self._run_main(["index", "--help"])
        for flag in ADVANCED_FLAGS:
            self.assertNotIn(flag, text)


if __name__ == "__main__":
    unittest.main()