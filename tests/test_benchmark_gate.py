"""Tests du gate de non-régression du benchmark (Lot H0).

Couvre la logique pure consommée par ``scripts/check_benchmark.sh`` :
- ``baseline_violations`` (comparaison aux planchers de
  ``tests/baseline_benchmark.json``) ;
- ``load_nl_queries`` (chargement du jeu curé de requêtes naturelles) ;
- déterminisme du dépôt fixture produit par
  ``scripts/make_benchmark_fixture.py`` (deux exécutions => commits
  bit-identiques, condition de stabilité des planchers).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from iacorrect.benchmark import (
    GATE_SLACK_DEFAULT,
    NlQuery,
    baseline_violations,
    gate_floor,
    gate_slack,
    load_nl_queries,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_SCRIPT = REPO_ROOT / "scripts" / "make_benchmark_fixture.py"


def _result() -> dict:
    """Résultat de benchmark minimal aux planchers par défaut des tests."""
    return {
        "modes": {
            "fts": {"recall_at_10": 0.82, "mrr": 0.82},
            "vector": {"recall_at_10": 0.95, "mrr": 0.78},
        },
        "nl_queries": {
            "count": 3,
            "modes": {
                "fts": {"recall_at_10": 0.96, "mrr": 0.91},
            },
        },
    }


def _baseline() -> dict:
    """Baseline dont les planchers sont exactement atteints par ``_result``."""
    return {
        "floors": {
            "modes": {
                "fts": {"recall_at_10": 0.82, "mrr": 0.82},
                "vector": {"recall_at_10": 0.95, "mrr": 0.78},
            },
            "nl_queries": {
                "fts": {"recall_at_10": 0.96, "mrr": 0.91},
            },
        }
    }


class TestBaselineViolations(unittest.TestCase):
    def test_no_violation_when_at_floors(self) -> None:
        self.assertEqual(baseline_violations(_result(), _baseline()), [])

    def test_violation_when_below_floor(self) -> None:
        result = _result()
        result["modes"]["fts"]["mrr"] = 0.5
        result["nl_queries"]["modes"]["fts"]["recall_at_10"] = 0.1
        violations = baseline_violations(result, _baseline())
        self.assertEqual(len(violations), 2)
        self.assertTrue(any("modes.fts.mrr" in v for v in violations))
        self.assertTrue(any("nl_queries.fts.recall_at_10" in v for v in violations))

    def test_missing_section_or_mode_is_violation(self) -> None:
        result = _result()
        del result["modes"]["vector"]
        del result["nl_queries"]
        violations = baseline_violations(result, _baseline())
        self.assertEqual(len(violations), 2)
        self.assertTrue(any("modes.vector" in v for v in violations))
        self.assertTrue(any("nl_queries.fts" in v for v in violations))

    def test_missing_metric_is_violation(self) -> None:
        result = _result()
        del result["modes"]["fts"]["mrr"]
        violations = baseline_violations(result, _baseline())
        self.assertEqual(violations, ["modes.fts.mrr: métrique absente"])

    def test_missing_floors_key_raises(self) -> None:
        with self.assertRaises(ValueError):
            baseline_violations(_result(), {})


class TestGateSlack(unittest.TestCase):
    """Politique de slack du gate H0 : tolère exactement UN cas de flip."""

    def test_slack_covers_one_case_flip(self) -> None:
        # Sur un fixture de 15 cas, un cas = 0.0667 > slack fixe 0.05 : le
        # slack doit couvrir au moins un pas de quantisation (1/n).
        self.assertGreaterEqual(gate_slack(15), 1 / 15)
        self.assertGreater(gate_slack(15), GATE_SLACK_DEFAULT)

    def test_slack_falls_back_to_default_for_large_fixtures(self) -> None:
        # 1/n déjà < 0.05 : le slack par défaut s'applique.
        self.assertEqual(gate_slack(40), GATE_SLACK_DEFAULT)
        self.assertEqual(gate_slack(1000), GATE_SLACK_DEFAULT)

    def test_one_case_flip_passes_two_flips_fail(self) -> None:
        n = 15
        measured = 1.0  # fixture parfaite : 15/15 dans le top-10
        floor = gate_floor(measured, n)
        one_flip = 14 / 15  # bruit flottant inter-machines : doit passer
        two_flips = 13 / 15  # vraie régression vraisemblable : doit violer
        self.assertGreaterEqual(one_flip, floor)
        self.assertLess(two_flips, floor)
        # Via baseline_violations, pour être sûr que la comparaison réelle
        # suit la même logique.
        result = _result()
        result["modes"]["vector"]["recall_at_10"] = one_flip
        baseline = {"floors": {"modes": {"vector": {"recall_at_10": floor}}}}
        self.assertEqual(baseline_violations(result, baseline), [])
        result["modes"]["vector"]["recall_at_10"] = two_flips
        self.assertTrue(baseline_violations(result, baseline))

    def test_floor_rounds_down_and_clamps_at_zero(self) -> None:
        # n=12 : un cas = 0.08333... ; le plancher arrondi doit rester <=
        # « mesuré - un cas » (l'arrondi vers le bas ne peut pas le dépasser).
        measured = 11 / 12
        floor = gate_floor(measured, 12)
        self.assertLessEqual(floor, measured - 1 / 12)
        # Clampage à zéro pour une métrique nulle.
        self.assertEqual(gate_floor(0.02, 15), 0.0)


class TestLoadNlQueries(unittest.TestCase):
    def _write(self, tmp: Path, payload: object) -> Path:
        path = tmp / "queries.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_valid_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(
                Path(tmp),
                [
                    {"query": "where is X?", "files": ["src/a.py", " src/b.py "]},
                    {"query": "how to Y?", "files": ["src/c.py"]},
                ],
            )
            queries = load_nl_queries(path)
        self.assertEqual(queries, [NlQuery("where is X?", ["src/a.py", "src/b.py"]),
                                   NlQuery("how to Y?", ["src/c.py"])])

    def test_not_a_list_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), {"query": "x", "files": ["a"]})
            with self.assertRaises(ValueError):
                load_nl_queries(path)

    def test_entry_not_an_object_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(Path(tmp), ["juste du texte"])
            with self.assertRaises(ValueError):
                load_nl_queries(path)

    def test_missing_or_empty_fields_raise(self) -> None:
        for bad in (
            {"query": "", "files": ["a"]},
            {"query": "q", "files": []},
            {"query": "q"},
            {"files": ["a"]},
            {"query": "   ", "files": ["a"]},
        ):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as tmp:
                path = self._write(Path(tmp), [bad])
                with self.assertRaises(ValueError):
                    load_nl_queries(path)


@unittest.skipUnless(shutil.which("git"), "git requis pour construire le fixture")
class TestFixtureDeterminism(unittest.TestCase):
    """Le fixture doit être bit-identique d'une exécution à l'autre : c'est
    la condition de stabilité des planchers du gate dans le temps."""

    def _build(self, target: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(FIXTURE_SCRIPT), str(target), "--quiet"],
            capture_output=True,
            text=True,
        )

    def test_two_builds_produce_identical_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hashes: list[list[str]] = []
            for name in ("a", "b"):
                repo = Path(tmp) / name
                proc = self._build(repo)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                log = subprocess.run(
                    ["git", "-C", str(repo), "log", "--format=%H %s %aI %cI"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout
                hashes.append(log.splitlines())
        self.assertEqual(hashes[0], hashes[1])
        self.assertGreater(len(hashes[0]), 20)

    def test_queries_file_is_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            proc = self._build(repo)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            queries = load_nl_queries(repo / "queries.json")
        self.assertGreaterEqual(len(queries), 10)
        for query in queries:
            self.assertTrue(query.query)
            self.assertTrue(query.files)

    def test_build_refuses_non_empty_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            (repo / "existant.txt").write_text("x", encoding="utf-8")
            proc = self._build(repo)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()