"""Lot F4 : chunks par taille max + réutilisation des embeddings par hash.

Couvre :

- ``MarkdownExtractor._split_chunked`` : découpage des longues sections en
  chunks <= ``MAX_CHUNK_CHARS``, frontières de paragraphe préférées, découpe
  à la dure des paragraphes surdimensionnés, offsets de lignes valides ;
- rétrocompatibilité : une section courte produit toujours un symbole sans
  suffixe (nom inchangé) ;
- intégration pipeline : un fichier modifié ne ré-embedme que ses symboles
  au ``content_hash`` changé (les chunks inchangés sont réutilisés depuis
  ``vec_item_map``).
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.extractors.base import sha256_text
from iacorrect.extractors.text_extractors import MarkdownExtractor


class _CountingEmbedder:
    """Embedder déterministe qui mémorise les textes envoyés à l'inférence."""

    def __init__(self, model_name: str, dim: int = 16) -> None:
        self.model_name = model_name
        self.dim = dim
        self.embedded_texts: list[str] = []

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        self.embedded_texts.extend(texts)
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _long_section(n_paragraphs: int, words_per_para: int = 120) -> str:
    """Page markdown : un titre + ``n_paragraphs`` paragraphes volumineux."""
    paras = []
    for p in range(n_paragraphs):
        words = [f"mot{p}_{i}" for i in range(words_per_para)]
        paras.append(" ".join(words))
    return "# Guide F4\n\n" + "\n\n".join(paras) + "\n"


class TestMarkdownChunking(unittest.TestCase):
    def setUp(self) -> None:
        self.extractor = MarkdownExtractor()
        self.max_chars = MarkdownExtractor.MAX_CHUNK_CHARS

    def test_short_section_unchanged_no_suffix(self) -> None:
        """Rétrocompat : section courte → un symbole, nom sans suffixe."""
        md = "# Title\n\nPetit paragraphe.\n\n## Sub\ntexte court."
        res = self.extractor.extract("README.md", md, sha256_text(md))
        self.assertEqual([s.name for s in res.symbols], ["Title", "Sub"])
        for sym in res.symbols:
            self.assertNotIn("(", sym.name)

    def test_long_section_split_into_bounded_chunks(self) -> None:
        md = _long_section(6)
        res = self.extractor.extract("g/guide.md", md, sha256_text(md))
        self.assertGreater(len(res.symbols), 1, "la longue section aurait dû être découpée")
        for sym in res.symbols:
            self.assertEqual(sym.symbol_type, "doc_section")
            self.assertLessEqual(len(sym.body_preview), self.max_chars)
            # Suffixe (i/n) présent dès qu'il y a plusieurs chunks.
            self.assertRegex(sym.name, r"^Guide F4 \(\d+/\d+\)$")
        # Tous les chunks partagent le même total (i/n identique pour n).
        totals = {sym.name.rsplit("/", 1)[1].rstrip(")") for sym in res.symbols}
        self.assertEqual(len(totals), 1)

    def test_no_paragraph_content_lost(self) -> None:
        """Chaque paragraphe d'origine survit dans au moins un chunk."""
        paras = [f"PARA{i} " + "x" * 900 for i in range(5)]
        md = "# T\n\n" + "\n\n".join(paras) + "\n"
        res = self.extractor.extract("t.md", md, sha256_text(md))
        joined = "\n".join(s.body_preview for s in res.symbols)
        for i in range(5):
            self.assertIn(f"PARA{i}", joined)

    def test_oversized_paragraph_hard_split(self) -> None:
        """Un paragraphe unique > max_chars est découpé à la dure."""
        md = "# T\n\n" + ("y" * (self.max_chars * 2 + 500)) + "\n"
        res = self.extractor.extract("t.md", md, sha256_text(md))
        self.assertGreaterEqual(len(res.symbols), 2)
        for sym in res.symbols:
            self.assertLessEqual(len(sym.body_preview), self.max_chars)
        total = sum(len(s.body_preview) for s in res.symbols)
        self.assertGreaterEqual(total, self.max_chars * 2)

    def test_paragraph_boundary_preferred(self) -> None:
        """Les chunks ne commencent pas en milieu de paragraphe quand
        une frontière de paragraphe existe."""
        paras = [f"START{i} " + "z" * 300 for i in range(8)]
        md = "# T\n\n" + "\n\n".join(paras) + "\n"
        res = self.extractor.extract("t.md", md, sha256_text(md))
        for sym in res.symbols:
            first = sym.body_preview.split("\n", 1)[0]
            self.assertTrue(
                first == "# T" or first.startswith("START"),
                f"chunk débutant en milieu de paragraphe : {first!r}",
            )

    def test_line_offsets_stay_within_section(self) -> None:
        """Les offsets de lignes des chunks restent dans la section d'origine
        et sont croissants (provenance préserve)."""
        md = _long_section(6)
        res = self.extractor.extract("g/guide.md", md, sha256_text(md))
        n_lines = len(md.splitlines())
        prev_start = 0
        for sym in res.symbols:
            self.assertGreaterEqual(sym.start_line, 1)
            self.assertLessEqual(sym.end_line, n_lines)
            self.assertGreaterEqual(sym.end_line, sym.start_line)
            self.assertGreaterEqual(sym.start_line, prev_start)
            prev_start = sym.start_line

    def test_chunk_content_hash_differs_per_chunk(self) -> None:
        """Deux chunks distincts ont des content_hash distincts (réutilisation
        d'embeddings fiable chunk par chunk)."""
        md = _long_section(6)
        res = self.extractor.extract("g/guide.md", md, sha256_text(md))
        hashes = [s.content_hash for s in res.symbols]
        self.assertEqual(len(hashes), len(set(hashes)))

    def test_output_version_bumped(self) -> None:
        """Le bump OUTPUT_VERSIONS force la ré-extraction des index existants."""
        from iacorrect.extractors import expected_version_for

        self.assertEqual(expected_version_for("markdown"), 5)


class TestChunkEmbeddingReuse(HermeticEmbeddingsMixin, unittest.TestCase):
    """Réutilisation des embeddings par ``content_hash`` au niveau symbole :
    un fichier modifié ne ré-embedme que ses chunks changés."""

    def setUp(self) -> None:
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.page = self.root / "guide.md"
        # 3 sections : A (longue, multi-chunks), B, C.
        long_a = "A" * 100 + "\n\n" + ("a" * 1500) + "\n\n" + ("b" * 1500)
        self.page.write_text(
            f"# Doc\n\n## Section A\n\n{long_a}\n\n## Section B\n\ncontenu B.\n\n"
            f"## Section C\n\ncontenu C.\n",
            encoding="utf-8",
        )
        self.settings = Settings(
            project_root=self.root,
            repo_dir=self.root,
            db_path=self.root / ".iacorrect" / "index.db",
            cache_dir=self.root / ".cache",
            embedding_model="model-a",
        )
        self.embedder = _CountingEmbedder("model-a")

    def _index(self) -> None:
        from iacorrect.indexer import index_repository

        index_repository(
            self.settings,
            embedder=self.embedder,
            summarize=False,
            generate_commit_messages=False,
        )

    def test_unchanged_file_reindexes_without_embedding(self) -> None:
        self._index()
        first_round = len(self.embedder.embedded_texts)
        self.assertGreater(first_round, 0)
        self.embedder.embedded_texts.clear()
        # Second passage : fichier inchangé → sauté au niveau fichier,
        # aucun texte d'embedding recalculé.
        self._index()
        self.assertEqual(self.embedder.embedded_texts, [])

    def test_modified_file_reuses_unchanged_chunk_hashes(self) -> None:
        self._index()
        n_first = len(self.embedder.embedded_texts)
        # Modification de la section B uniquement : les chunks de A et C
        # gardent leur content_hash → leurs embeddings sont réutilisés.
        self.page.write_text(
            "# Doc\n\n## Section A\n\n"
            + "A" * 100
            + "\n\n"
            + ("a" * 1500)
            + "\n\n"
            + ("b" * 1500)
            + "\n\n## Section B\n\nCONTENU B MODIFIE.\n\n## Section C\n\ncontenu C.\n",
            encoding="utf-8",
        )
        self.embedder.embedded_texts.clear()
        self._index()
        # Seulement le chunk modifié (section B) a été ré-embedé.
        self.assertEqual(len(self.embedder.embedded_texts), 1)
        self.assertIn("CONTENU B MODIFIE", self.embedder.embedded_texts[0])
        self.assertLess(len(self.embedder.embedded_texts), n_first)