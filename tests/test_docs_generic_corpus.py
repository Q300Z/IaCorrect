"""Corpus documentaire « tout format » (lot F — agnostique au format).

Couvre :

- ``GenericTextExtractor`` : repli texte brut pour tout fichier sans
  extracteur dédié (``.rst``, fichiers sans extension…), découpage en
  chunks, rôle ``doc`` ;
- ``get_extractor`` / ``extract_file`` : le repli n'est actif que sur
  demande explicite (``allow_generic_text=True``) — l'indexation d'un
  projet de code reste stricte ;
- rejet des binaires (octet NUL) dans le scan avec repli activé ;
- ``index_corpus`` : indexe bout-en-bout les formats inattendus ;
- ``search_corpora`` / ``CORPUS_ROLES`` : tous les rôles d'un corpus sont
  cherchables (code/tests/configs d'un corpus-projet compris).
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.docs import corpus_db_path, index_corpus, search_corpora
from iacorrect.docs.search import CORPUS_ROLES
from iacorrect.extractors import extract_file, get_extractor
from iacorrect.extractors.text_extractors import GenericTextExtractor
from iacorrect.indexer import index_repository
from iacorrect.indexer.scan import _is_supported_file

_RST = """zzgeneric : reStructuredText is a documentation format.

Overview
--------

This corpus page exercises the generic text extractor fallback.
"""

_DOCKERFILE = """FROM python:3.12-slim
WORKDIR /app
COPY zzgeneric-docker .
CMD ["python", "-m", "app"]
"""

_PY_IN_CORPUS = """def zzgeneric_code(marker):
    return marker
"""

_LONG = "zzgeneric chunking " * 400  # > MAX_CHUNK_CHARS (2000)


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


class TestGenericExtractor(unittest.TestCase):
    """Le repli texte brut n'est actif que sur demande explicite."""

    def test_unknown_extension_is_ignored_by_default(self) -> None:
        self.assertIsNone(get_extractor("docs/notes.rst"))
        self.assertIsNone(get_extractor("Dockerfile"))
        self.assertIsNone(get_extractor("LICENSE"))

    def test_generic_fallback_when_allowed(self) -> None:
        extractor = get_extractor("docs/notes.rst", allow_generic_text=True)
        self.assertIsInstance(extractor, GenericTextExtractor)
        # Les extensions connues gardent leur extracteur dédié.
        self.assertNotIsInstance(
            get_extractor("guide.md", allow_generic_text=True), GenericTextExtractor
        )

    def test_extracts_rst_as_text_with_doc_role(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "notes.rst"
            path.write_text(_RST, encoding="utf-8")
            extraction = extract_file(root, "notes.rst", allow_generic_text=True)
        self.assertIsNotNone(extraction)
        assert extraction is not None
        self.assertEqual(extraction.language, "text")
        self.assertEqual(extraction.file_role, "doc")
        self.assertTrue(extraction.symbols)
        self.assertIn("zzgeneric", extraction.class_skeleton)

    def test_extracts_extensionless_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Dockerfile").write_text(_DOCKERFILE, encoding="utf-8")
            extraction = extract_file(root, "Dockerfile", allow_generic_text=True)
        self.assertIsNotNone(extraction)
        assert extraction is not None
        self.assertEqual(extraction.language, "text")

    def test_long_file_is_chunked(self) -> None:
        extractor = GenericTextExtractor()
        extraction = extractor.extract(
            "long.txt", _LONG, hashlib.sha256(_LONG.encode()).hexdigest()
        )
        self.assertGreater(len(extraction.symbols), 1)
        # Chaque chunk porte une préview bornée.
        for symbol in extraction.symbols:
            self.assertLessEqual(len(symbol.body_preview), extractor.MAX_CHUNK_CHARS + 64)

    def test_binary_rejected_when_fallback_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "blob.bin").write_bytes(b"\x00\x01\x02binary")
            settings = Settings(
                project_root=root,
                repo_dir=root,
                db_path=root / "index.db",
                allow_generic_text=True,
            )
            # Repli activé mais binaire (NUL) : toujours rejeté.
            self.assertFalse(_is_supported_file("blob.bin", settings))
            # Sans repli : simple ignorance (comportement historique).
            strict = Settings(
                project_root=root, repo_dir=root, db_path=root / "index.db"
            )
            self.assertFalse(_is_supported_file("blob.bin", strict))
            # Texte quelconque avec repli : accepté.
            (root / "notes.rst").write_text(_RST, encoding="utf-8")
            self.assertTrue(_is_supported_file("notes.rst", settings))
            self.assertFalse(_is_supported_file("notes.rst", strict))


class TestCorpusGenericIndexing(HermeticEmbeddingsMixin, unittest.TestCase):
    """``index_corpus`` indexe les formats inattendus d'un corpus."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.corpus = self.root / "guides"
        self.corpus.mkdir()
        (self.corpus / "notes.rst").write_text(_RST, encoding="utf-8")
        (self.corpus / "Dockerfile").write_text(_DOCKERFILE, encoding="utf-8")
        (self.corpus / "helper.py").write_text(_PY_IN_CORPUS, encoding="utf-8")
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.root,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
        )
        self.embedder = _DeterministicEmbedder("model-a")

    def _indexed_paths(self) -> dict[str, str]:
        conn = connect(corpus_db_path(self.settings, self.corpus))
        try:
            return {
                row["path"]: row["language"]
                for row in conn.execute("SELECT path, language FROM files")
            }
        finally:
            conn.close()

    def test_unexpected_formats_are_indexed(self) -> None:
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        languages = self._indexed_paths()
        # Rien de silencieusement ignoré : les trois formats sont indexés.
        self.assertIn("notes.rst", languages)
        self.assertIn("Dockerfile", languages)
        self.assertEqual(languages["notes.rst"], "text")
        self.assertEqual(languages["Dockerfile"], "text")
        # Le .py d'un corpus-projet garde son extracteur dédié.
        self.assertEqual(languages["helper.py"], "python")

    def test_rst_content_is_searchable(self) -> None:
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        settings = Settings(
            project_root=self.root,
            repo_dir=self.root,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
            docs_enabled=True,
            docs_paths=(self.corpus,),
        )
        results = search_corpora(
            settings, self.embedder, "zzgeneric", top_k=10, mode="fts"
        )
        self.assertTrue(results, "le contenu .rst doit être trouvable")
        paths = [hit.file_path for _slug, _root, hits in results for hit in hits]
        self.assertIn("notes.rst", paths)

    def test_corpus_code_file_is_searchable(self) -> None:
        # CORPUS_ROLES : un corpus est documentaire de bout en bout — les
        # fichiers « code » d'un corpus-projet restent cherchables (l'ancien
        # include_docs=True ne retenait que le rôle « doc »).
        self.assertEqual(CORPUS_ROLES, ("code", "doc", "test", "config"))
        index_corpus(self.settings, self.corpus, embedder=self.embedder)
        settings = Settings(
            project_root=self.root,
            repo_dir=self.root,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
            docs_enabled=True,
            docs_paths=(self.corpus,),
        )
        results = search_corpora(
            settings, self.embedder, "zzgeneric_code", top_k=10, mode="fts"
        )
        paths = [hit.file_path for _slug, _root, hits in results for hit in hits]
        self.assertIn("helper.py", paths)

    def test_project_indexing_stays_strict(self) -> None:
        # L'indexation d'un projet de code (allow_generic_text=False par
        # défaut) ignore toujours les extensions inconnues.
        index_repository(
            self.settings,
            embedder=self.embedder,
            summarize=False,
            generate_commit_messages=False,
        )
        conn = connect(self.settings.db_path)
        try:
            paths = {
                row["path"]
                for row in conn.execute("SELECT path FROM files")
            }
        finally:
            conn.close()
        self.assertIn("guides/helper.py", paths)  # extension connue : indexée
        self.assertNotIn("guides/notes.rst", paths)  # repli désactivé : ignorée
        self.assertNotIn("guides/Dockerfile", paths)


if __name__ == "__main__":
    unittest.main()