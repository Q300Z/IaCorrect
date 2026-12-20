"""Lot H1 — contexte structurel des textes embedés + migration one-shot.

Deux garanties testées ici :

1. :func:`iacorrect.indexer._build_symbol_embed_text` préfixe le texte embedé
   par le contexte structurel (chemin relatif complet, ``package_name``,
   ``title``/``description`` du frontmatter) sous un plafond global ;
2. la clé méta ``embed_context_version`` pilote une migration one-shot : un
   index dont la version stockée est antérieure (ou absente — index hérité)
   re-embed TOUS les vecteurs de symboles au run incrémental suivant, en
   préservant les résumés de fichiers, sans jamais toucher au canal FTS ni
   aux versions d'extraction.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.extractors import ExtractedSymbol, FileExtraction
from iacorrect.indexer import EMBED_CONTEXT_VERSION, _build_symbol_embed_text, index_repository


class _DeterministicEmbedder:
    """Embedder déterministe (16 dims) pour tests, sans ONNX."""

    dim = 16

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(self.dim)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


_APP = (
    "def alpha(x):\n"
    '    """Première fonction."""\n'
    "    return x + 1\n"
    "\n"
    "class Beta:\n"
    "    def gamma(self):\n"
    "        return 2\n"
)

_DOC = (
    "---\n"
    "title: Guide de déploiement\n"
    "description: Comment déployer en production\n"
    "---\n"
    "\n"
    "# Mise en route\n"
    "\n"
    "Suivre les étapes décrites ci-dessous pour le déploiement.\n"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        check=True,
    )


def _make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text(_APP, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text(_DOC, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _settings(root: Path, repo: Path) -> Settings:
    return Settings(
        project_root=root,
        repo_dir=repo,
        db_path=root / "index.db",
        cache_dir=root / ".cache",
        embedding_model="test-model",
    )


def _meta(db: Path) -> dict[str, str]:
    conn = connect(db)
    try:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()


def _symbol_count(db: Path) -> int:
    conn = connect(db)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0])
    finally:
        conn.close()


class TestBuildSymbolEmbedText(unittest.TestCase):
    """Construction du texte embedé : préfixes structurels, ordre, plafond."""

    @staticmethod
    def _ext(**overrides) -> FileExtraction:
        base = dict(
            path="src/services/parser/Parser.java",
            content_hash="h",
            language="java",
            file_role="code",
            package_name="com.demo.parser",
        )
        base.update(overrides)
        return FileExtraction(**base)

    @staticmethod
    def _sym(**overrides) -> ExtractedSymbol:
        base = dict(
            parent_name="Parser",
            name="parse",
            symbol_type="method",
            signature="String parse(String input)",
            doc="Analyse le texte d'entrée.",
            body_preview="return input.trim();",
            start_line=1,
            end_line=3,
            content_hash="s",
        )
        base.update(overrides)
        return ExtractedSymbol(**base)

    def test_full_relative_path_and_package_prefix(self):
        text = _build_symbol_embed_text(self._ext(), self._sym())
        # Le chemin relatif COMPLET vient en premier (distingue deux Parser.java
        # homonymes dans des répertoires distincts), puis le package, puis le
        # symbole qualifié.
        first_line = text.splitlines()[0]
        self.assertTrue(first_line.startswith("src/services/parser/Parser.java"))
        self.assertIn("com.demo.parser", first_line)
        self.assertIn("Parser.parse (method)", first_line)
        # Contenu historique toujours présent après les préfixes.
        self.assertIn("String parse(String input)", text)
        self.assertIn("Doc: Analyse le texte d'entrée.", text)

    def test_frontmatter_title_and_description(self):
        ext = self._ext(
            path="docs/guide.md",
            language="markdown",
            file_role="doc",
            frontmatter={"title": "Guide de déploiement", "description": "Déployer en production"},
        )
        sym = self._sym(parent_name="docs/guide.md", name="Mise en route", symbol_type="doc_section")
        text = _build_symbol_embed_text(ext, sym)
        self.assertIn("Title: Guide de déploiement", text)
        self.assertIn("Description: Déployer en production", text)
        # Le préfixe reste le chemin complet même pour un chunk doc.
        self.assertTrue(text.startswith("docs/guide.md"))

    def test_minimal_header_without_package_or_frontmatter(self):
        text = _build_symbol_embed_text(self._ext(package_name="", frontmatter={}), self._sym())
        self.assertTrue(text.startswith("src/services/parser/Parser.java"))
        self.assertNotIn("Title:", text)
        self.assertNotIn("Description:", text)

    def test_global_cap_and_prefix_survives_truncation(self):
        ext = self._ext()
        sym = self._sym(body_preview="x" * 100_000)
        text = _build_symbol_embed_text(ext, sym)
        self.assertLessEqual(len(text), 2000)
        # Le contexte structurel préfixe : il survit à la troncature globale.
        self.assertTrue(text.startswith("src/services/parser/Parser.java"))


class TestEmbedContextMigration(HermeticEmbeddingsMixin, unittest.TestCase):
    """Migration one-shot pilotée par la clé méta ``embed_context_version``."""

    def setUp(self) -> None:
        super().setUp()  # HermeticEmbeddingsMixin : détection auto GPU désactivée
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = _make_repo(self.root)
        self.settings = _settings(self.root, self.repo)
        self.embedder = _DeterministicEmbedder("test-model")

    def test_fresh_index_records_version_and_does_not_announce_reembed(self):
        res = index_repository(self.settings, full=True, embedder=self.embedder)
        self.assertFalse(res["embed_context_reembedded"])
        self.assertEqual(_meta(self.settings.db_path)["embed_context_version"], "2")
        self.assertEqual(str(EMBED_CONTEXT_VERSION), "2")

    def test_legacy_index_reembeds_all_symbols_and_preserves_summaries(self):
        # Index initial, puis simulation d'un index hérité : on retire la clé
        # méta (version "1" implicite) et on pose un résumé de fichier.
        index_repository(self.settings, full=True, embedder=self.embedder)
        conn = connect(self.settings.db_path)
        conn.execute("DELETE FROM meta WHERE key = 'embed_context_version'")
        conn.execute("UPDATE files SET summary = 'Résumé préservé'")
        conn.commit()
        conn.close()
        total_symbols = _symbol_count(self.settings.db_path)
        self.assertGreater(total_symbols, 0)

        res = index_repository(self.settings, full=False, embedder=self.embedder)

        self.assertTrue(res["embed_context_reembedded"])
        # Tous les symboles sont re-embedés, aucun réutilisé (le hash de
        # contenu est inchangé mais le texte embedé a changé de version).
        self.assertEqual(res["reused_symbols"], 0)
        self.assertEqual(res["embedded_symbols"], total_symbols)
        # Résumés préservés (pas de régénération LLM) et version courante.
        conn = connect(self.settings.db_path)
        try:
            summaries = {
                r["path"]: r["summary"] for r in conn.execute("SELECT path, summary FROM files")
            }
        finally:
            conn.close()
        self.assertTrue(summaries, "aucun fichier indexé")
        self.assertTrue(all(s == "Résumé préservé" for s in summaries.values()))
        self.assertEqual(
            _meta(self.settings.db_path)["embed_context_version"], "2"
        )

    def test_downgrade_to_version_one_triggers_reembed(self):
        # Variante « version explicite antérieure » : la clé porte "1".
        index_repository(self.settings, full=True, embedder=self.embedder)
        conn = connect(self.settings.db_path)
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'embed_context_version'")
        conn.commit()
        conn.close()

        res = index_repository(self.settings, full=False, embedder=self.embedder)
        self.assertTrue(res["embed_context_reembedded"])
        self.assertEqual(res["reused_symbols"], 0)
        self.assertEqual(res["embedded_symbols"], _symbol_count(self.settings.db_path))

    def test_steady_state_after_migration_never_reembeds(self):
        index_repository(self.settings, full=True, embedder=self.embedder)
        # Run de migration (clé absente) puis run suivant sans changement.
        conn = connect(self.settings.db_path)
        conn.execute("DELETE FROM meta WHERE key = 'embed_context_version'")
        conn.commit()
        conn.close()
        index_repository(self.settings, full=False, embedder=self.embedder)

        res = index_repository(self.settings, full=False, embedder=self.embedder)
        self.assertFalse(res["embed_context_reembedded"])
        self.assertEqual(res["embedded_symbols"], 0)

    def test_reembed_survives_fingerprint_short_circuit(self):
        # Le fingerprint E2 peut vider les candidats quand rien n'a changé :
        # la migration doit malgré tout re-embeder tous les vecteurs.
        index_repository(self.settings, full=True, embedder=self.embedder)
        # Run incrémental (aucun changement) : écrit le fingerprint, aucun candidat.
        first = index_repository(self.settings, full=False, embedder=self.embedder)
        self.assertEqual(first["embedded_symbols"], 0)

        # Index hérité : la clé méta disparaît, le fingerprint reste intact.
        conn = connect(self.settings.db_path)
        conn.execute("DELETE FROM meta WHERE key = 'embed_context_version'")
        conn.commit()
        conn.close()

        res = index_repository(self.settings, full=False, embedder=self.embedder)
        self.assertTrue(res["embed_context_reembedded"])
        self.assertEqual(res["reused_symbols"], 0)
        self.assertEqual(res["embedded_symbols"], _symbol_count(self.settings.db_path))

    def test_crash_mid_migration_leaves_no_mixed_vectors(self):
        """Un crash pendant le re-embed ne peut plus mélanger les versions v1/v2.

        La purge atomique des vecteurs de symboles AVANT le re-embed garantit
        qu'après un crash en cours de migration, ``vec_item_map`` ne contient
        que des vecteurs v2 déjà écrits (ou rien) — jamais de mélange
        sémantiquement incohérent dans les résultats de recherche. Le run
        suivant rejoue le re-embed complet (clé méta toujours absente).
        """
        index_repository(self.settings, full=True, embedder=self.embedder)
        # Index hérité : la clé méta disparaît -> re-embed global au run suivant.
        conn = connect(self.settings.db_path)
        conn.execute("DELETE FROM meta WHERE key = 'embed_context_version'")
        conn.commit()
        conn.close()
        self.assertGreater(_symbol_count(self.settings.db_path), 0)

        class _CrashEmbedder(_DeterministicEmbedder):
            def embed_passages(
                self, texts: list[str], batch_size: int = 64
            ) -> list[list[float]]:
                raise RuntimeError("crash simulé pendant le re-embed")

        with self.assertRaises(RuntimeError):
            index_repository(self.settings, full=False, embedder=_CrashEmbedder("test-model"))

        # Aucun vecteur de symboles v1 ne subsiste : la purge pré-migration a
        # tout vidé, et le crash a eu lieu avant la première écriture.
        conn = connect(self.settings.db_path)
        try:
            remaining = conn.execute(
                "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'symbol'"
            ).fetchone()[0]
            files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(remaining, 0)
        self.assertGreater(files, 0)
        # La clé méta n'a jamais été écrite : le prochain run rejoue la
        # migration (at-least-once).
        self.assertNotIn("embed_context_version", _meta(self.settings.db_path))


if __name__ == "__main__":
    unittest.main()