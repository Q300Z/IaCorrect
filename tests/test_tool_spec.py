"""Spec d'arguments partagée (P2-10) : `tool-spec.json` est la source de vérité
unique des 10 outils OpenCode `iacorrect_*`.

Ces tests verrouillent la cohérence entre :
- la spec (`integrations/opencode/.opencode/tool-spec.json`) : structure,
  types, contraintes, mapping CLI (flag/positionnel) ;
- le parser CLI (`iacorrect.cli.build_parser`) : chaque sous-commande et chaque
  flag déclarés dans la spec existent réellement côté argparse ;
- la documentation (`references/parameters.md`) : chaque outil et chaque
  paramètre de la spec y est documenté ;
- le plugin OpenCode : il charge la spec et génère schémas + clés acceptées
  depuis elle (aucune liste dupliquée dans le code).

Aucun subprocess, aucun réseau, aucun conteneur : introspection pure.
"""

from __future__ import annotations

import argparse
import json
import re
import unittest
from pathlib import Path

from iacorrect.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "integrations" / "opencode" / ".opencode" / "tool-spec.json"
PLUGIN_TS = REPO_ROOT / "integrations" / "opencode" / ".opencode" / "plugins" / "iacorrect.ts"
PARAMETERS_MD = (
    REPO_ROOT
    / "integrations"
    / "opencode"
    / ".opencode"
    / "skills"
    / "iacorrect"
    / "references"
    / "parameters.md"
)

EXPECTED_TOOLS = {
    "iacorrect_stats",
    "iacorrect_bootstrap",
    "iacorrect_search",
    "iacorrect_analyze",
    "iacorrect_index",
    "iacorrect_query",
    # P2-10 : outils granulaires 100 % SQL (aucun embedder, aucun LLM).
    "iacorrect_find_references",
    "iacorrect_find_implementations",
    "iacorrect_skeleton",
    "iacorrect_ui_strings",
}


def load_spec() -> dict:
    with SPEC_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def subparser_for(command: str) -> argparse.ArgumentParser:
    parser = build_parser()
    sub_action = next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    return sub_action.choices[command]


def option_strings(subparser: argparse.ArgumentParser) -> set[str]:
    strings: set[str] = set()
    for action in subparser._actions:
        strings.update(action.option_strings)
    return strings


def positional_dests(subparser: argparse.ArgumentParser) -> set[str]:
    return {action.dest for action in subparser._actions if not action.option_strings}


def md_section(tool: str) -> str:
    """Extrait la section `## <tool>` de parameters.md (jusqu'au titre suivant)."""
    text = PARAMETERS_MD.read_text(encoding="utf-8")
    match = re.search(
        rf"^## {re.escape(tool)}\n(.*?)(?=^## |\Z)", text, flags=re.DOTALL | re.MULTILINE
    )
    assert match is not None, f"section '## {tool}' absente de parameters.md"
    return match.group(1)


class TestToolSpecStructure(unittest.TestCase):
    def test_spec_file_valid_and_complete(self) -> None:
        spec = load_spec()
        self.assertEqual(spec["version"], 1)
        tools = spec["tools"]
        self.assertEqual({tool["name"] for tool in tools}, EXPECTED_TOOLS)
        self.assertEqual(len(tools), len(EXPECTED_TOOLS), "outil dupliqué dans la spec")

    def test_each_tool_has_metadata_and_params(self) -> None:
        for tool in load_spec()["tools"]:
            with self.subTest(tool=tool["name"]):
                self.assertTrue(tool["description"].strip())
                self.assertIsInstance(tool["cli_command"], str)
                self.assertTrue(tool["cli_command"])
                self.assertTrue(tool["params"], "aucun paramètre déclaré")
                for name, param in tool["params"].items():
                    self.assertIn("type", param, f"{tool['name']}.{name} : type manquant")
                    self.assertTrue(
                        param.get("description", "").strip(),
                        f"{tool['name']}.{name} : description manquante",
                    )


class TestSpecMatchesCliParser(unittest.TestCase):
    def test_cli_commands_exist(self) -> None:
        for tool in load_spec()["tools"]:
            with self.subTest(tool=tool["name"]):
                subparser_for(tool["cli_command"])  # KeyError si absente

    def test_declared_flags_exist_in_cli(self) -> None:
        for tool in load_spec()["tools"]:
            subparser = subparser_for(tool["cli_command"])
            available = option_strings(subparser)
            for name, param in tool["params"].items():
                flag = param.get("flag")
                if flag is None:
                    continue
                with self.subTest(tool=tool["name"], param=name, flag=flag):
                    self.assertIn(flag, available)

    def test_positional_params_match_cli(self) -> None:
        for tool in load_spec()["tools"]:
            subparser = subparser_for(tool["cli_command"])
            positionals = positional_dests(subparser)
            for name, param in tool["params"].items():
                if not param.get("positional"):
                    continue
                with self.subTest(tool=tool["name"], param=name):
                    self.assertIn(name, positionals)

    def test_required_params_are_positional_or_flagged(self) -> None:
        # Un paramètre `required` doit avoir un canal CLI clair : positionnel
        # (argument de position) ou flag explicite — sinon le plugin ne peut
        # jamais le propager correctement.
        for tool in load_spec()["tools"]:
            for name, param in tool["params"].items():
                if not param.get("required"):
                    continue
                with self.subTest(tool=tool["name"], param=name):
                    self.assertTrue(param.get("positional") or param.get("flag"))

    def test_numeric_constraints_sane(self) -> None:
        for tool in load_spec()["tools"]:
            for name, param in tool["params"].items():
                if "minimum" not in param and "maximum" not in param:
                    continue
                with self.subTest(tool=tool["name"], param=name):
                    low = param.get("minimum", float("-inf"))
                    high = param.get("maximum", float("inf"))
                    self.assertLess(low, high)


class TestSpecMatchesDocs(unittest.TestCase):
    def test_all_tools_and_params_documented(self) -> None:
        for tool in load_spec()["tools"]:
            section = md_section(tool["name"])
            for name in tool["params"]:
                with self.subTest(tool=tool["name"], param=name):
                    self.assertIn(name, section, f"paramètre '{name}' non documenté")


class TestPluginConsumesSpec(unittest.TestCase):
    def test_plugin_loads_spec_file(self) -> None:
        source = PLUGIN_TS.read_text(encoding="utf-8")
        self.assertIn("tool-spec.json", source)
        self.assertIn("buildInputSchema", source)
        self.assertIn("acceptedKeys", source)

    def test_no_hardcoded_allowed_key_lists(self) -> None:
        # Chaque appel rejectUnknownKeys doit recevoir sa liste depuis la spec
        # (acceptedKeys), jamais un tableau littéral de clés. Le nombre de sites
        # d'appel n'est plus égal au nombre d'outils depuis P2-10 : les handlers
        # granulaires partagent une factorisation (addGranularTool, un seul site
        # d'appel). L'invariant « tout outil de la spec est registered par le
        # plugin » est vérifié séparément ci-dessous.
        source = PLUGIN_TS.read_text(encoding="utf-8")
        calls = re.findall(r"rejectUnknownKeys\(\s*\w+\s*,\s*[^,()]+\s*,\s*([^)]+)\)", source)
        self.assertGreaterEqual(len(calls), 1, "aucun appel rejectUnknownKeys dans le plugin")
        for allowed in calls:
            with self.subTest(allowed=allowed.strip()):
                self.assertIn("acceptedKeys(", allowed)
        for tool in EXPECTED_TOOLS:
            with self.subTest(tool=tool):
                self.assertIn(tool, source, f"outil {tool} non référencé par le plugin")


if __name__ == "__main__":
    unittest.main()