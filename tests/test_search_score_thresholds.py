"""Seuils de score configurables (``[search].min_score`` / ``max_score``).

Couvre :

- parsing toml : valeurs valides, nombres négatifs refusés, ``min_score``
  supérieur à ``max_score`` refusé, type invalide refusé ;
- drapeaux CLI ``--min-score`` / ``--max-score`` (factory ``_nonneg_float``)
  et leur application via ``_apply_search_overrides`` (CLI > toml) ;
- filtrage effectif dans ``iacorrect search`` sur le score **final** des
  hits (post-fusion RRF), indépendamment de ``--min-sim``.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect import cli
from iacorrect.cli.options import _nonneg_float
from iacorrect.cli.support import _apply_search_overrides
from iacorrect.config import Settings, WorkspaceConfig

_CODE = """def zzshared(user, token):
    # zzshared : validate the authentication token before refreshing.
    return token
"""


def _run_main(argv: list[str]) -> tuple[int, str, str]:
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


def _write_toml(root: Path, body: str) -> Path:
    toml = root / "iacorrect.toml"
    toml.write_text(body, encoding="utf-8")
    return toml


class TestTomlScoreThresholds(unittest.TestCase):
    """Parsing de ``[search].min_score`` / ``max_score`` depuis le toml."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _ws(self, body: str) -> WorkspaceConfig:
        toml = _write_toml(self.root, body)
        return WorkspaceConfig.from_toml(toml)

    def test_valid_thresholds_are_parsed(self) -> None:
        ws = self._ws("[search]\nmin_score = 0.02\nmax_score = 0.5\n")
        self.assertAlmostEqual(ws.search_min_score, 0.02)
        self.assertAlmostEqual(ws.search_max_score, 0.5)

    def test_defaults_are_disabled(self) -> None:
        ws = self._ws("[search]\n")
        self.assertIsNone(ws.search_min_score)
        self.assertIsNone(ws.search_max_score)

    def test_negative_threshold_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._ws("[search]\nmin_score = -0.5\n")
        with self.assertRaises(ValueError):
            self._ws("[search]\nmax_score = -1\n")

    def test_min_above_max_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._ws("[search]\nmin_score = 0.8\nmax_score = 0.2\n")

    def test_non_numeric_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self._ws('[search]\nmin_score = "high"\n')

    def test_thresholds_reach_settings(self) -> None:
        # Les valeurs du toml sont répercutées dans Settings via
        # ``settings_for_project`` (priorité toml > défaut).
        ws = self._ws(
            '[search]\nmin_score = 0.03\n\n[projects.demo]\npath = "."\n'
        )
        settings = ws.settings_for_project("demo")
        self.assertAlmostEqual(settings.search_min_score, 0.03)


class TestNonnegFloatParser(unittest.TestCase):
    """Factory ``_nonneg_float`` des drapeaux ``--min-score``/``--max-score``."""

    def test_accepts_zero_and_positive(self) -> None:
        parse = _nonneg_float("--min-score")
        self.assertEqual(parse("0"), 0.0)
        self.assertAlmostEqual(parse("0.02"), 0.02)

    def test_rejects_negative(self) -> None:
        parse = _nonneg_float("--min-score")
        with self.assertRaises(argparse.ArgumentTypeError):
            parse("-0.1")

    def test_rejects_non_numeric(self) -> None:
        parse = _nonneg_float("--max-score")
        with self.assertRaises(argparse.ArgumentTypeError):
            parse("abc")


class TestSearchOverrides(unittest.TestCase):
    """``_apply_search_overrides`` : CLI > toml, ``None`` préserve le toml."""

    def test_flags_override_toml_values(self) -> None:
        s = Settings(search_min_score=0.1, search_max_score=0.9)
        args = argparse.Namespace(min_score=0.05, max_score=0.5)
        s = _apply_search_overrides(s, args)
        self.assertAlmostEqual(s.search_min_score, 0.05)
        self.assertAlmostEqual(s.search_max_score, 0.5)

    def test_absent_flags_preserve_toml_values(self) -> None:
        s = Settings(search_min_score=0.1, search_max_score=0.9)
        args = argparse.Namespace()
        s = _apply_search_overrides(s, args)
        self.assertAlmostEqual(s.search_min_score, 0.1)
        self.assertAlmostEqual(s.search_max_score, 0.9)


class _FakeEmbedder:
    """Embedder déterministe (dimension fixe) sans ONNX."""

    def __init__(self, model_name: str, dim: int = 16) -> None:
        self.model_name = model_name
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        import hashlib

        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _fake_make_embedder(model_name: str, cache_dir: Path, *args: object, **kwargs: object):
    return _FakeEmbedder(model_name)


class TestScoreThresholdsCli(HermeticEmbeddingsMixin, unittest.TestCase):
    """Contrat utilisateur : ``iacorrect search`` fenêtre le score final."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.proj = self.root / "proj"
        self.proj.mkdir()
        (self.proj / "app.py").write_text(_CODE, encoding="utf-8")
        self.toml = _write_toml(self.root, "")
        self.db = self.root / "index.db"

    def _search(self, argv: list[str]) -> tuple[int, str, str]:
        with (
            mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder),
            mock.patch("iacorrect.indexer.make_embedder", _fake_make_embedder),
            mock.patch.dict(os.environ, {"IACORRECT_EMBEDDING_MODEL": "model-a"}),
        ):
            code, _out, err = _run_main(
                [
                    "index",
                    "--repo",
                    str(self.proj),
                    "--config",
                    str(self.toml),
                    "--db",
                    str(self.db),
                ]
            )
            self.assertEqual(code, 0, err)
            return _run_main(argv)

    def test_min_score_keeps_all_results_when_low(self) -> None:
        code, out, _err = self._search(
            ["search", "zzshared", "--json", "--min-score", "0",
             "--config", str(self.toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        hits = json.loads(out)
        self.assertTrue(hits, "un seuil bas ne doit rien filtrer")

    def test_min_score_filters_everything_when_high(self) -> None:
        # Score composite « hybrid_graph » bien < 1 : un seuil à 1 élimine tout.
        code, out, err = self._search(
            ["search", "zzshared", "--json", "--min-score", "1",
             "--config", str(self.toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        self.assertIn("score hors fenêtre", err)
        self.assertEqual(json.loads(out), [])

    def test_max_score_filters_everything_when_low(self) -> None:
        # Tout hit a un score strictement > 0 (preuve lexicale) : max 0 élimine tout.
        code, out, err = self._search(
            ["search", "zzshared", "--json", "--max-score", "0",
             "--config", str(self.toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        self.assertIn("score hors fenêtre", err)
        self.assertEqual(json.loads(out), [])

    def test_max_score_keeps_all_when_generous(self) -> None:
        code, out, err = self._search(
            ["search", "zzshared", "--json", "--max-score", "999",
             "--config", str(self.toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        self.assertNotIn("score hors fenêtre", err)
        self.assertTrue(json.loads(out))

    def test_toml_threshold_applies_without_flag(self) -> None:
        toml = _write_toml(self.root, "[search]\nmin_score = 1\n")
        code, out, err = self._search(
            ["search", "zzshared", "--json", "--config", str(toml),
             "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        self.assertIn("score hors fenêtre", err)
        self.assertEqual(json.loads(out), [])

    def test_flag_overrides_toml(self) -> None:
        toml = _write_toml(self.root, "[search]\nmin_score = 1\n")
        code, out, _err = self._search(
            ["search", "zzshared", "--json", "--min-score", "0",
             "--config", str(toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out), "--min-score 0 prime sur le toml")


if __name__ == "__main__":
    unittest.main()