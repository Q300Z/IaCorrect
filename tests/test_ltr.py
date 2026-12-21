"""H4 — Tests du re-classement LTR : features, logistique, modèle, rerank, entraînement."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect, init_schema
from iacorrect.indexer import index_repository
from iacorrect.ltr import (
    FEATURE_NAMES,
    LtrModel,
    build_feature_context,
    extract_features,
    predict,
    symbol_tokens,
    tokenize_query,
    train_logistic,
)
from iacorrect.ltr_train import train_and_evaluate
from iacorrect.retriever import HybridRetriever


class _DeterministicEmbedder:
    """Embedder déterministe (dimension fixe) pour tests, sans ONNX."""

    def __init__(self, model_name: str, dim: int = 16) -> None:
        self.model_name = model_name
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git", "-C", str(repo), "-c", "commit.gpgsign=false",
            "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid",
            *args,
        ],
        capture_output=True,
        check=True,
    )


class TestTokenization(unittest.TestCase):
    def test_tokenize_query_drops_stopwords_and_short_tokens(self) -> None:
        tokens = tokenize_query("corriger le bug de refresh token null")
        self.assertIn("corriger", tokens)
        self.assertIn("refresh", tokens)
        self.assertIn("token", tokens)
        self.assertNotIn("le", tokens)
        self.assertNotIn("de", tokens)

    def test_symbol_tokens_splits_snake_and_camel(self) -> None:
        self.assertEqual(
            symbol_tokens("refreshToken"), {"refreshtoken", "refresh", "token"}
        )
        self.assertEqual(symbol_tokens("foo_bar_baz"), {"foo", "bar", "baz"})
        # Les stopwords sont écartés même dans les symboles.
        self.assertNotIn("the", symbol_tokens("fetchTheData"))


class TestLogisticTraining(unittest.TestCase):
    def test_train_logistic_separates_linear_data(self) -> None:
        x = [[1.0, 0.0]] * 30 + [[0.0, 1.0]] * 30
        y = [1.0] * 30 + [0.0] * 30
        weights, bias = train_logistic(x, y, epochs=200)
        self.assertGreater(predict(LtrModel(weights, bias, list(FEATURE_NAMES)), [1.0, 0.0]), 0.5)
        self.assertLess(predict(LtrModel(weights, bias, list(FEATURE_NAMES)), [0.0, 1.0]), 0.5)

    def test_train_logistic_rejects_empty_and_single_class(self) -> None:
        with self.assertRaises(ValueError):
            train_logistic([], [])
        with self.assertRaises(ValueError):
            train_logistic([[1.0]], [1.0])
        with self.assertRaises(ValueError):
            train_logistic([[1.0], [0.5]], [0.0, 0.0])


class TestModelSerialization(unittest.TestCase):
    def test_save_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.json"
            model = LtrModel(weights=[0.5, -1.0], bias=0.25, feature_names=list(FEATURE_NAMES))
            model.save(path)
            loaded = LtrModel.load(path)
            self.assertEqual(loaded.weights, [0.5, -1.0])
            self.assertEqual(loaded.bias, 0.25)
            self.assertEqual(loaded.feature_names, list(FEATURE_NAMES))

    def test_load_rejects_wrong_kind(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps({"kind": "autre", "weights": [], "bias": 0.0,
                                        "feature_names": list(FEATURE_NAMES)}))
            with self.assertRaises(ValueError):
                LtrModel.load(path)

    def test_load_rejects_feature_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.json"
            path.write_text(json.dumps({"kind": "iacorrect-ltr", "weights": [0.1], "bias": 0.0,
                                        "feature_names": ["legacy_feature"]}))
            with self.assertRaises(ValueError):
                LtrModel.load(path)

    def test_predict_dimension_mismatch(self) -> None:
        model = LtrModel(weights=[0.1, 0.2], bias=0.0, feature_names=list(FEATURE_NAMES))
        with self.assertRaises(ValueError):
            predict(model, [0.1])

    def test_predict_bounded(self) -> None:
        model = LtrModel(weights=[10.0], bias=0.0, feature_names=list(FEATURE_NAMES))
        score = predict(model, [1.0])
        self.assertGreater(score, 0.0)
        self.assertLess(score, 1.0)


class TestFeatureContext(unittest.TestCase):
    """Features v1 sur une mini-DB construite à la main (tables existantes)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "mini.db"
        self.conn = connect(self.db)
        self.addCleanup(self.conn.close)
        init_schema(self.conn)
        self.conn.executescript(
            """
            INSERT INTO files (path, content_hash, file_role) VALUES
                ('a.c', 'h1', 'code'),
                ('b.h', 'h2', 'code');
            INSERT INTO symbols (file_path, name, symbol_type, content_hash) VALUES
                ('a.c', 'foo_bar', 'function', 's1'),
                ('b.h', 'foo_decl', 'function', 's2');
            INSERT INTO file_imports (file_path, imported_symbol) VALUES
                ('a.c', 'b.h');
            INSERT INTO commits (hash, message, committed_at) VALUES
                ('c1', 'message', '2026-12-01T00:00:00+00:00');
            INSERT INTO commit_files (commit_hash, file_path) VALUES
                ('c1', 'a.c');
            """
        )
        self.conn.commit()

    def test_features_v1(self) -> None:
        ctx = build_feature_context(self.conn)
        pool = [("a.c", 2.0), ("b.h", 1.0)]
        sources = {"a.c": {"fts", "vector"}, "b.h": {"fts"}}
        cos = {"a.c": 0.8, "b.h": None}
        feats = extract_features(ctx, {"foo"}, pool, sources, cos)
        names = list(FEATURE_NAMES)
        a = dict(zip(names, feats[0], strict=True))
        b = dict(zip(names, feats[1], strict=True))

        # Rang et score de fusion normalisés.
        self.assertAlmostEqual(a["rank_norm"], 1.0)
        self.assertAlmostEqual(b["rank_norm"], 0.0)
        self.assertAlmostEqual(a["fusion_norm"], 1.0)
        self.assertAlmostEqual(b["fusion_norm"], 0.5)
        # Cosinus : None → 0.0.
        self.assertAlmostEqual(a["cosine"], 0.8)
        self.assertAlmostEqual(b["cosine"], 0.0)
        # Canaux contributeurs / 8.
        self.assertAlmostEqual(a["channels"], 0.25)
        self.assertAlmostEqual(b["channels"], 0.125)
        # a.c définit foo_bar (match « foo ») et inclut b.h (défini foo_decl).
        self.assertEqual(a["defines_match"], 1.0)
        self.assertEqual(a["includes_match"], 1.0)
        self.assertEqual(b["defines_match"], 1.0)
        self.assertEqual(b["includes_match"], 0.0)
        # Récence : a.c a un commit récent ; b.h jamais committé → 0.
        self.assertGreater(a["recency"], 0.0)
        self.assertEqual(b["recency"], 0.0)
        # Proximité : connectivité structurelle SYMÉTRIQUE — a.c inclut b.h,
        # donc les deux fichiers sont connectés (1.0 chacun dans ce pool).
        self.assertAlmostEqual(a["proximity"], 1.0)
        self.assertAlmostEqual(b["proximity"], 1.0)


class TestRetrieverRerank(HermeticEmbeddingsMixin, unittest.TestCase):
    """Le mode ``hybrid_graph_ltr`` re-classe le vivier via le modèle injecté."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        repo = self.root / "repo"
        repo.mkdir()
        for i in "abcdef":
            (repo / f"widget_{i}.py").write_text(
                f"def widget_{i}_handler():\n    return {i}\n", encoding="utf-8"
            )
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "initial import of widget handler modules")
        self.repo = repo
        self.settings = Settings(
            project_root=self.root,
            repo_dir=repo,
            db_path=self.root / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
        )
        self.embedder = _DeterministicEmbedder("model-a")
        index_repository(self.settings, full=True, embedder=self.embedder)

    def _search(self, ltr_model: LtrModel | None, mode: str):
        conn = connect(self.settings.db_path, read_only=True)
        self.addCleanup(conn.close)
        ret = HybridRetriever(conn, self.embedder, ltr_model=ltr_model)
        return ret.search_files(
            lexical_query="widget handler",
            semantic_query="widget handler",
            mode=mode,
            top_k=20,
            roles=("code",),
        )

    def test_ltr_mode_without_model_behaves_like_base(self) -> None:
        base = [h.file_path for h in self._search(None, "hybrid_graph")]
        suffix = [h.file_path for h in self._search(None, "hybrid_graph_ltr")]
        self.assertGreater(len(base), 1)
        self.assertEqual(base, suffix)

    def test_rank_flip_model_reverses_fusion_order(self) -> None:
        # Modèle qui inverse strictement le rang de fusion : le meilleur
        # candidat fusionné doit tomber en dernier.
        flip = LtrModel(
            weights=[-1.0] + [0.0] * (len(FEATURE_NAMES) - 1),
            bias=0.0,
            feature_names=list(FEATURE_NAMES),
        )
        base = [h.file_path for h in self._search(None, "hybrid_graph")]
        reranked = [h.file_path for h in self._search(flip, "hybrid_graph_ltr")]
        self.assertEqual(len(base), len(reranked))
        self.assertEqual(sorted(base), sorted(reranked))
        self.assertEqual(reranked, list(reversed(base)))


class TestTrainAndEvaluate(HermeticEmbeddingsMixin, unittest.TestCase):
    """Bout-en-bout : minage Git → split temporel → entraînement → rapport."""

    def test_end_to_end_training_on_small_repo(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        repo = root / "repo"
        repo.mkdir()
        # c1 crée les 4 fichiers (statut A — non miné, anti-fuite « future
        # file ») ; c2..c5 modifient chacun un fichier existant (statut M —
        # minable : messages ≥ 20 caractères, 1-5 fichiers de code).
        files = {
            "alpha.py": "def render_alpha_widget():\n    return 1\n",
            "beta.py": "def parse_beta_config():\n    return 2\n",
            "gamma.py": "def emit_gamma_event():\n    return 3\n",
            "delta.py": "def track_delta_metric():\n    return 4\n",
        }
        for fname, content in files.items():
            (repo / fname).write_text(content, encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "initial scaffold with the four module stubs")
        commits = [
            ("alpha.py", "def render_alpha_widget():\n    return 1\n\n\ndef _helper_alpha():\n    return True\n",
             "implement render_alpha_widget for the alpha display pipeline"),
            ("beta.py", "def parse_beta_config():\n    return 2\n\n\ndef _validate_beta(cfg):\n    return cfg\n",
             "add parse_beta_config loader with validation for beta settings"),
            ("gamma.py", "def emit_gamma_event():\n    return 3\n\n\ndef _bus_gamma(evt):\n    return evt\n",
             "emit gamma events through the event bus in emit_gamma_event"),
            ("delta.py", "def track_delta_metric():\n    return 4\n\n\ndef _dash_delta(m):\n    return m\n",
             "track delta metrics inside track_delta_metric for dashboards"),
        ]
        for fname, content, msg in commits:
            (repo / fname).write_text(content, encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", msg)

        settings = Settings(
            project_root=root,
            repo_dir=repo,
            db_path=root / "index.db",
            cache_dir=root / ".cache",
            embedding_model="model-a",
        )
        index_repository(
            settings, full=True, embedder=_DeterministicEmbedder("model-a")
        )

        out = root / "ltr.json"
        embedder = _DeterministicEmbedder("model-a")
        with mock.patch(
            "iacorrect.ltr_train.make_embedder", return_value=embedder
        ):
            report = train_and_evaluate(
                settings, out_path=out, pool=20, epochs=100, train_frac=0.75
            )
        self.assertTrue(out.exists())
        self.assertEqual(report["n_cases_train"] + report["n_cases_holdout"], report["n_cases"])
        self.assertGreater(report["n_samples_train"], 0)
        self.assertIn("holdout_before", report)
        self.assertIn("holdout_after", report)
        # Le modèle sauvegardé se recharge et ses features correspondent.
        model = LtrModel.load(out)
        self.assertEqual(model.feature_names, list(FEATURE_NAMES))
        self.assertEqual(len(model.weights), len(FEATURE_NAMES))


class TestCliParser(unittest.TestCase):
    def test_search_accepts_ltr_flag_and_ltr_train_exists(self) -> None:
        from iacorrect.cli.parsers import build_parser

        parser = build_parser()
        args = parser.parse_args(["search", "foo", "--ltr", "/tmp/m.json"])
        self.assertEqual(args.ltr, "/tmp/m.json")
        args = parser.parse_args(
            ["benchmark", "--limit", "5", "--ltr", "/tmp/m.json", "--json"]
        )
        self.assertEqual(args.ltr, "/tmp/m.json")
        args = parser.parse_args(["ltr-train", "--out", "/tmp/m.json"])
        self.assertEqual(args.out, "/tmp/m.json")
        self.assertEqual(args.pool, 50)
        self.assertEqual(args.train_frac, 0.8)


if __name__ == "__main__":
    unittest.main()
