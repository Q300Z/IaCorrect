"""Lot F3 : recherche multi-corpus — fusion RRF projet + corpus ``[docs]``.

Couvre :

- ``fuse_hits_rrf`` : fusion par rangs (RRF), pondération projet/corpus,
  distinction ``(corpus, file_path)``, troncature ``top_k``, réécriture du
  score ;
- ``search_corpora`` : provenance (slug + URL ``source`` du frontmatter via
  ``doc_meta``), corpus non indexé ignoré avec avertissement, modèle
  d'embedding divergent ignoré, staleness annotée contre le corpus,
  garantie lecture seule ;
- CLI ``iacorrect search`` : fusion projet + corpus (JSON et texte),
  exclusion par ``--no-docs-corpus``.
"""

from __future__ import annotations

import hashlib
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
from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.docs import corpus_db_path, corpus_slug, index_corpus, search_corpora
from iacorrect.docs.search import CORPUS_WEIGHT, RRF_K, fuse_hits_rrf
from iacorrect.indexer import index_repository
from iacorrect.retriever import RetrievalHit

_CODE = """def authenticate(user, token):
    # zzshared : validate the authentication token before refreshing.
    return token
"""

_DOC = """---
title: "Backpressure Handling"
source: https://example.com/reactive/backpressure/
description: "Flow control strategies for reactive Python pipelines."
---

zzshared : backpressure prevents fast producers from overwhelming slow consumers.

## Strategies

Buffering, dropping, and sampling are the classic approaches.
"""

_PLAIN = "# Index\n\nOverview of the guide.\n"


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


def _fake_make_embedder(model_name: str, cache_dir: Path, *args: object, **kwargs: object):
    return _DeterministicEmbedder(model_name)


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


def _hit(path: str, corpus: str = "") -> RetrievalHit:
    return RetrievalHit(file_path=path, score=0.99, corpus=corpus)


class TestFuseHitsRrf(unittest.TestCase):
    def test_single_list_preserves_order_and_rewrites_score(self) -> None:
        a, b = _hit("a.md"), _hit("b.md")
        fused = fuse_hits_rrf([(1.0, [a, b])])
        self.assertEqual([h.file_path for h in fused], ["a.md", "b.md"])
        self.assertAlmostEqual(a.score, 1.0 / (RRF_K + 1))
        self.assertAlmostEqual(b.score, 1.0 / (RRF_K + 2))
        # Le score d'origine (0.99) est bien réécrit par la fusion.
        self.assertLess(a.score, 0.5)

    def test_project_ranks_beat_corpus_at_equal_rank_with_weight(self) -> None:
        p1, p2, c1 = _hit("p1"), _hit("p2"), _hit("c1", corpus="g-12345678")
        fused = fuse_hits_rrf([(1.0, [p1, p2]), (CORPUS_WEIGHT, [c1])])
        # 1/61 > 1/62 > 0.85/61 : le projet prime à rang égal.
        self.assertEqual([h.file_path for h in fused], ["p1", "p2", "c1"])

    def test_equal_weight_ties_keep_insertion_order(self) -> None:
        p1, c1 = _hit("p1"), _hit("c1", corpus="g-12345678")
        fused = fuse_hits_rrf([(1.0, [p1]), (1.0, [c1])])
        self.assertEqual([h.file_path for h in fused], ["p1", "c1"])

    def test_same_path_in_two_namespaces_stays_distinct(self) -> None:
        proj = _hit("shared.md")
        corpus = _hit("shared.md", corpus="g-12345678")
        fused = fuse_hits_rrf([(1.0, [proj]), (CORPUS_WEIGHT, [corpus])])
        self.assertEqual(len(fused), 2)
        self.assertEqual({h.corpus for h in fused}, {"", "g-12345678"})

    def test_same_namespace_same_path_accumulates(self) -> None:
        a1, a2 = _hit("dup.md"), _hit("dup.md")
        fused = fuse_hits_rrf([(1.0, [a1]), (1.0, [a2])])
        self.assertEqual(len(fused), 1)
        self.assertAlmostEqual(fused[0].score, 1 / (RRF_K + 1) + 1 / (RRF_K + 1))

    def test_top_k_truncates(self) -> None:
        hits = [_hit(f"f{i}.md") for i in range(5)]
        fused = fuse_hits_rrf([(1.0, hits)], top_k=2)
        self.assertEqual([h.file_path for h in fused], ["f0.md", "f1.md"])

    def test_empty_lists(self) -> None:
        self.assertEqual(fuse_hits_rrf([]), [])
        self.assertEqual(fuse_hits_rrf([(1.0, [])]), [])


class _CorpusFixture(HermeticEmbeddingsMixin, unittest.TestCase):
    """Projet + corpus indexés dans des bases dédiées (F2/F3)."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.proj = self.root / "proj"
        self.proj.mkdir()
        (self.proj / "app.py").write_text(_CODE, encoding="utf-8")
        self.corpus = self.root / "guides"
        self.corpus.mkdir()
        (self.corpus / "reactive.md").write_text(_DOC, encoding="utf-8")
        (self.corpus / "INDEX.md").write_text(_PLAIN, encoding="utf-8")
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.proj,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
            docs_enabled=True,
            docs_paths=(self.corpus,),
        )
        self.embedder = _DeterministicEmbedder("model-a")

    def _index_all(self) -> None:
        index_repository(
            self.settings,
            embedder=self.embedder,
            summarize=False,
            generate_commit_messages=False,
        )
        index_corpus(self.settings, self.corpus, embedder=self.embedder)

    def _corpus_db(self) -> Path:
        return corpus_db_path(self.settings, self.corpus)


class TestSearchCorpora(_CorpusFixture):
    def test_corpus_hit_with_provenance(self) -> None:
        self._index_all()
        results = search_corpora(
            self.settings, self.embedder, "backpressure", top_k=10, mode="fts"
        )
        self.assertEqual(len(results), 1)
        slug, root, hits = results[0]
        self.assertEqual(slug, corpus_slug(self.corpus))
        self.assertEqual(root, self.corpus)
        by_path = {h.file_path: h for h in hits}
        self.assertIn("reactive.md", by_path)
        hit = by_path["reactive.md"]
        self.assertEqual(hit.corpus, slug)
        self.assertEqual(hit.source_url, "https://example.com/reactive/backpressure/")
        self.assertFalse(hit.stale)
        # INDEX.md (sans frontmatter) : pas d'URL source.
        if "INDEX.md" in by_path:
            self.assertEqual(by_path["INDEX.md"].source_url, "")

    def test_disabled_docs_returns_empty(self) -> None:
        self._index_all()
        disabled = Settings(
            project_root=self.root,
            repo_dir=self.proj,
            db_path=self.root / ".iacorrect" / "index.db",
            docs_enabled=False,
            docs_paths=(self.corpus,),
        )
        self.assertEqual(search_corpora(disabled, self.embedder, "x", top_k=5), [])

    def test_missing_corpus_db_warns_and_is_skipped(self) -> None:
        self._index_all()
        unindexed = self.root / "not-indexed"
        unindexed.mkdir()
        settings = Settings(
            project_root=self.root,
            repo_dir=self.proj,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
            docs_enabled=True,
            docs_paths=(unindexed, self.corpus),
        )
        warns: list[str] = []
        results = search_corpora(
            settings,
            self.embedder,
            "backpressure",
            top_k=5,
            mode="fts",
            warn=warns.append,
        )
        self.assertEqual(len(results), 1)  # seul le corpus indexé répond
        self.assertEqual(len(warns), 1)
        self.assertIn("non indexé", warns[0])
        self.assertIn(str(unindexed), warns[0])

    def test_model_mismatch_corpus_is_skipped_with_warning(self) -> None:
        self._index_all()
        # Ré-étiquette la base corpus avec un autre modèle d'embedding.
        conn = connect(self._corpus_db())
        try:
            conn.execute(
                "UPDATE meta SET value = 'model-b' WHERE key = 'embedding_model'"
            )
            conn.commit()
        finally:
            conn.close()
        warns: list[str] = []
        results = search_corpora(
            self.settings,
            self.embedder,
            "backpressure",
            top_k=5,
            mode="fts",
            warn=warns.append,
        )
        self.assertEqual(results, [])
        self.assertEqual(len(warns), 1)
        self.assertIn("modèle", warns[0])

    def test_stale_corpus_page_is_flagged(self) -> None:
        self._index_all()
        (self.corpus / "reactive.md").write_text(
            _DOC + "\nModifié après indexation.\n", encoding="utf-8"
        )
        _results = search_corpora(
            self.settings, self.embedder, "backpressure", top_k=5, mode="fts"
        )
        _slug, _root, hits = _results[0]
        hit = next(h for h in hits if h.file_path == "reactive.md")
        self.assertTrue(hit.stale)

    def test_search_is_read_only_on_corpus_sources(self) -> None:
        self._index_all()

        def snapshot() -> list[tuple[str, str]]:
            return sorted(
                (str(p.relative_to(self.corpus)), p.read_bytes().hex())
                for p in self.corpus.rglob("*")
                if p.is_file()
            )

        before = snapshot()
        search_corpora(self.settings, self.embedder, "backpressure", top_k=5, mode="fts")
        self.assertEqual(before, snapshot())


class TestDocsSearchCli(HermeticEmbeddingsMixin, unittest.TestCase):
    """Contrat utilisateur : ``iacorrect search`` fusionne projet + corpus."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.proj = self.root / "proj"
        self.proj.mkdir()
        (self.proj / "app.py").write_text(_CODE, encoding="utf-8")
        self.corpus = self.root / "guides"
        self.corpus.mkdir()
        (self.corpus / "reactive.md").write_text(_DOC, encoding="utf-8")
        toml = self.root / "iacorrect.toml"
        toml.write_text(
            '[docs]\nenabled = true\npaths = ["guides"]\n', encoding="utf-8"
        )
        self.toml = toml
        self.db = self.root / "index.db"

    def _run_indexed(self, argv: list[str]) -> tuple[int, str, str]:
        """Indexe projet + corpus puis exécute ``argv`` (embedder hermitique).

        ``index`` résout l'embedder via ``iacorrect.indexer.make_embedder``
        (pipeline), ``docs``/``search`` via ``iacorrect.cli.make_embedder`` :
        les deux cibles sont patchées.
        """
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
            code, _out, err = _run_main(
                [
                    "docs",
                    str(self.corpus),
                    "--config",
                    str(self.toml),
                    "--db",
                    str(self.db),
                ]
            )
            self.assertEqual(code, 0, err)
            return _run_main(argv)

    def _search(self, query: str, extra: list[str] | None = None) -> list[dict]:
        code, out, err = self._run_indexed(
            ["search", query, "--config", str(self.toml), "--db", str(self.db), *(extra or [])]
        )
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_json_fuses_corpus_with_provenance(self) -> None:
        payload = self._search("backpressure", ["--json"])
        self.assertTrue(payload, "au moins un hit corpus attendu")
        hit = next(h for h in payload if h["corpus"])
        self.assertEqual(hit["file_path"], "reactive.md")
        self.assertEqual(hit["corpus"], corpus_slug(self.corpus))
        self.assertEqual(hit["source_url"], "https://example.com/reactive/backpressure/")
        # Le projet (indexé sur proj/ seulement) n'a pas de contenu « backpressure ».
        self.assertTrue(all(h["corpus"] == "" for h in payload if h["file_path"] != "reactive.md"))

    def test_json_fusion_project_and_corpus_shared_term(self) -> None:
        payload = self._search("zzshared", ["--json"])
        paths = {h["file_path"] for h in payload}
        self.assertIn("app.py", paths)  # hit projet
        self.assertIn("reactive.md", paths)  # hit corpus
        corpus_hits = [h for h in payload if h["corpus"]]
        self.assertEqual([h["file_path"] for h in corpus_hits], ["reactive.md"])

    def test_no_docs_corpus_flag_excludes_corpus(self) -> None:
        # Terme présent dans le projet ET le corpus : sans le flag les deux
        # répondent (cf. test_json_fusion_project_and_corpus_shared_term),
        # avec le flag seul le projet reste.
        payload = self._search("zzshared", ["--json", "--no-docs-corpus"])
        paths = {h["file_path"] for h in payload}
        self.assertIn("app.py", paths)
        self.assertNotIn("reactive.md", paths)
        self.assertEqual([h for h in payload if h["corpus"]], [])

    def test_text_output_shows_corpus_tag_and_source_url(self) -> None:
        code, out, err = self._run_indexed(
            ["search", "backpressure", "--config", str(self.toml), "--db", str(self.db)]
        )
        self.assertEqual(code, 0, err)
        self.assertIn(f"[corpus:{corpus_slug(self.corpus)}]", out)
        self.assertIn("source: https://example.com/reactive/backpressure/", out)

    def test_missing_corpus_db_does_not_fail_search(self) -> None:
        # Corpus déclaré mais jamais indexé : la recherche projet continue,
        # avec un avertissement explicite.
        (self.corpus / "reactive.md").unlink()
        toml2 = self.root / "iacorrect2.toml"
        toml2.write_text(
            '[docs]\nenabled = true\npaths = ["missing-guides"]\n', encoding="utf-8"
        )
        db2 = self.root / "index2.db"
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
                    str(toml2),
                    "--db",
                    str(db2),
                ]
            )
            self.assertEqual(code, 0, err)
            code, out, err = _run_main(
                ["search", "zzshared", "--config", str(toml2), "--db", str(db2), "--json"]
            )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual([h["file_path"] for h in payload], ["app.py"])
        self.assertIn("non indexé", err)


if __name__ == "__main__":
    unittest.main()