"""Lot F2 : corpus documentaire externe ([docs]) — base dédiée, lecture seule.

Couvre :

- ``corpus_slug`` / ``corpus_db_path`` : base dédiée stockée **hors du
  corpus** (``<dossier de l'index>/corpus/<slug>.db``) ;
- ``index_corpus`` : indexation bout-en-bout d'un corpus Markdown (frontmatter
  inclus), garantie lecture seule des sources, ré-indexation incrémentale ;
- section ``[docs]`` du toml (enabled/paths, défauts, validation) ;
- sous-commande CLI ``iacorrect docs``.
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
from iacorrect.config import Settings, WorkspaceConfig
from iacorrect.db import connect
from iacorrect.docs import corpus_db_path, corpus_slug, index_corpus

_DOC = """---
title: "Backpressure Handling"
source: https://softwarepatternslexicon.com/python/reactive/backpressure/
description: "Flow control strategies for reactive Python pipelines."
---

Backpressure prevents fast producers from overwhelming slow consumers.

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


class TestCorpusSlug(unittest.TestCase):
    def test_deterministic_and_path_sensitive(self) -> None:
        a = corpus_slug(Path("/data/guides"))
        b = corpus_slug(Path("/data/guides"))
        self.assertEqual(a, b)
        # Même basename, chemin différent → slug différent (pas de collision).
        self.assertNotEqual(a, corpus_slug(Path("/other/guides")))

    def test_basename_sanitized_and_readable(self) -> None:
        slug = corpus_slug(Path("/data/Mon Corpus!"))
        self.assertTrue(slug.startswith("Mon-Corpus-"))
        self.assertRegex(slug, r"Mon-Corpus-[0-9a-f]{8}$")

    def test_empty_basename_falls_back(self) -> None:
        slug = corpus_slug(Path("/data/..."))
        self.assertTrue(slug.startswith("corpus-"))


class TestCorpusDbPath(unittest.TestCase):
    def test_db_is_outside_corpus_and_under_index_dir(self) -> None:
        settings = Settings(
            project_root=Path("/proj"),
            repo_dir=Path("/proj"),
            db_path=Path("/proj/.iacorrect/index.db"),
        )
        p = corpus_db_path(settings, Path("/data/guides"))
        self.assertEqual(p.parent, Path("/proj/.iacorrect/corpus"))
        # Garantie lecture seule : la base n'est jamais dans le corpus.
        self.assertNotIn("/data/guides", str(p))


class TestIndexCorpus(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.corpus = self.root / "corpus"
        (self.corpus / "01-reactive").mkdir(parents=True)
        (self.corpus / "01-reactive" / "backpressure.md").write_text(_DOC, encoding="utf-8")
        (self.corpus / "INDEX.md").write_text(_PLAIN, encoding="utf-8")
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.root,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
        )
        self.embedder = _DeterministicEmbedder("model-a")

    def _snapshot(self) -> list[str]:
        return sorted(str(p.relative_to(self.corpus)) for p in self.corpus.rglob("*"))

    def test_indexes_corpus_into_dedicated_db_read_only(self) -> None:
        before = self._snapshot()
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        # Lecture seule : aucune écriture dans le corpus.
        self.assertEqual(before, self._snapshot())

        db = corpus_db_path(self.settings, self.corpus)
        self.assertTrue(db.exists())
        conn = connect(db)
        try:
            file_count = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            self.assertEqual(file_count, 2)
            row = conn.execute(
                "SELECT title, source, guide FROM doc_meta"
                " WHERE file_path = '01-reactive/backpressure.md'"
            ).fetchone()
            self.assertEqual(row["title"], "Backpressure Handling")
            self.assertEqual(row["source"], "https://softwarepatternslexicon.com/python/reactive/backpressure/")
            self.assertEqual(row["guide"], "01-reactive")
            # L'index projet (hors corpus) n'a pas été créé par docs.
            self.assertFalse((self.root / ".iacorrect" / "index.db").exists())
        finally:
            conn.close()

    def test_rerun_is_incremental_no_rewrite(self) -> None:
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        conn = connect(corpus_db_path(self.settings, self.corpus))
        try:
            before = {
                r["path"]: r["updated_at"]
                for r in conn.execute("SELECT path, updated_at FROM files")
            }
        finally:
            conn.close()
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        conn = connect(corpus_db_path(self.settings, self.corpus))
        try:
            after = {
                r["path"]: r["updated_at"]
                for r in conn.execute("SELECT path, updated_at FROM files")
            }
        finally:
            conn.close()
        self.assertEqual(before, after)  # rien de réécrit : hash inchangé

    def test_missing_corpus_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            index_corpus(self.settings, self.corpus / "absent", embedder=self.embedder)

    def test_no_llm_phase_is_invoked(self) -> None:
        # Les phases LLM (résumés, messages de commit) sont désactivées pour
        # les corpus : aucune table ne doit être peuplée.
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        conn = connect(corpus_db_path(self.settings, self.corpus))
        try:
            summarized = conn.execute(
                "SELECT COUNT(*) FROM files WHERE summary IS NOT NULL"
            ).fetchone()[0]
            self.assertEqual(summarized, 0)
        finally:
            conn.close()


class TestDocsConfig(unittest.TestCase):
    def _write_toml(self, root: Path, body: str) -> Path:
        toml = root / "iacorrect.toml"
        toml.write_text(body, encoding="utf-8")
        return toml

    def test_docs_section_parsed_and_paths_resolved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "guides").mkdir()
            toml = self._write_toml(
                root,
                '[docs]\nenabled = true\npaths = ["guides", "~/ext-docs"]\n',
            )
            ws = WorkspaceConfig.from_toml(toml)
            self.assertTrue(ws.docs_enabled)
            self.assertEqual(ws.docs_paths[0], (root / "guides").resolve())
            self.assertEqual(ws.docs_paths[1], Path("~/ext-docs").expanduser().resolve())
            # Répercuté dans Settings (les deux chemins de résolution).
            s = Settings.from_toml(toml_path=toml)
            self.assertTrue(s.docs_enabled)
            self.assertEqual(s.docs_paths, ws.docs_paths)

    def test_defaults_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml = self._write_toml(Path(td), "[search]\nmode = 'fts'\n")
            ws = WorkspaceConfig.from_toml(toml)
            self.assertFalse(ws.docs_enabled)
            self.assertEqual(ws.docs_paths, ())
            s = Settings.from_toml(toml_path=toml)
            self.assertFalse(s.docs_enabled)

    def test_paths_must_be_a_list(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml = self._write_toml(Path(td), '[docs]\nenabled = true\npaths = "guides"\n')
            with self.assertRaises(ValueError):
                WorkspaceConfig.from_toml(toml)


class TestDocsCli(HermeticEmbeddingsMixin, unittest.TestCase):
    def test_docs_without_corpus_errors_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = os.getcwd()
            os.chdir(td)  # pas de iacorrect.toml → aucun corpus déclaré
            try:
                code, _out, err = _run_main(["docs"])
            finally:
                os.chdir(cwd)
            self.assertEqual(code, 1)
            self.assertIn("Aucun corpus", err)
            self.assertIn("[docs]", err)
            self.assertNotIn("Traceback", err)

    def test_docs_index_cli_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            corpus = root / "guides"
            corpus.mkdir()
            (corpus / "page.md").write_text(_DOC, encoding="utf-8")
            toml = self._write_toml(root)
            argv = [
                "docs",
                str(corpus),
                "--config",
                str(toml),
                "--db",
                str(root / "index.db"),
            ]
            with (
                mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder),
                mock.patch.dict(os.environ, {"IACORRECT_EMBEDDING_MODEL": "model-a"}),
            ):
                code, out, err = _run_main(argv)
            self.assertEqual(code, 0, err)
            payload = json.loads(out)  # un objet par corpus indexé
            self.assertIsInstance(payload, dict)
            db = corpus_db_path(
                Settings(project_root=root, db_path=root / "index.db"), corpus
            )
            self.assertTrue(db.exists())
            conn = connect(db)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM files").fetchone()[0], 1)
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM doc_meta").fetchone()[0], 1
                )
            finally:
                conn.close()

    @staticmethod
    def _write_toml(root: Path, body: str = "") -> Path:
        toml = root / "iacorrect.toml"
        toml.write_text(body, encoding="utf-8")
        return toml