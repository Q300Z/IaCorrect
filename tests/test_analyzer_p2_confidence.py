"""Lot P2-8 (retour terrain Agelid/Logipol V5, déc. 2026) : fenêtrage des
candidats de ``analyze_issue`` par ``[search].min_score/max_score`` et champ
``confidence`` (high/medium/low) dans la sortie.

Contexte terrain : les tickets hors périmètre (ex. #385) recevaient un top_k
de contexte sans aucun signe de confiance. Désormais :
- les candidats symboliques/file sont fenêtrés par la fenêtre de score
  (mêmes sémantiques que le CLI ``search`` : score final post-RRF) ;
- ``analyze_issue`` expose ``confidence`` : « low » quand aucun candidat ne
  dépasse la borne de pertinence → l'agent doit dire « hors périmètre »
  plutôt qu'inventer un diagnostic.

Zéro rupture : défauts None = aucun filtrage ; clés de sortie existantes
conservées (``confidence`` est un ajout).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from test_analyzer_p0 import _FakeEmbedder, _ScriptedLLM

from iacorrect.analyzer import analyze_issue
from iacorrect.config import Settings
from iacorrect.db import connect, init_schema


def _make_indexed_repo(root: Path) -> None:
    """Dépôt minimal avec FTS peuplé : un seul symbole ``op1`` indexé.

    Avec un canal FTS unique au rang 1, le score RRF final mesuré est
    ≈ 0,0205 (1/61 pour le rang + prior fichier plafonné) — au-dessus de la
    borne de pertinence par défaut (0,02) : le fixture produit donc un
    candidat « medium » par défaut, déterministe.
    """
    conn = connect(root / "scope.db")
    init_schema(conn, 4)
    fp = "src/main/AuthService.java"
    conn.execute(
        "INSERT INTO files(path, content_hash, language, file_role, package_name) "
        "VALUES (?, 'h', 'java', 'code', 'com.app')",
        (fp,),
    )
    conn.execute(
        "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, "
        "doc, body_preview, start_line, end_line, content_hash) "
        "VALUES (1, ?, 'AuthService', 'op1', 'method', 'void op1()', '', 'void op1()', 1, 10, 'h1')",
        (fp,),
    )
    conn.execute(
        "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, "
        "doc, body_preview, tokens) VALUES (1, ?, 'AuthService', 'op1', 'void op1()', "
        "'', 'void op1()', 'op1 op authservice java')",
        (fp,),
    )
    conn.commit()
    conn.close()
    (root / fp).parent.mkdir(parents=True, exist_ok=True)
    (root / fp).write_text(
        "class AuthService {\n  void op1() {}\n}\n", encoding="utf-8"
    )


class TestAnalyzeConfidence(unittest.TestCase):
    """Champ ``confidence`` + fenêtrage par seuils dans ``analyze_issue``."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        _make_indexed_repo(self.root)
        self.settings = Settings(project_root=self.root, db_path=self.root / "scope.db")

    def _analyze(self, **settings_overrides) -> dict:
        for key, value in settings_overrides.items():
            setattr(self.settings, key, value)
        return analyze_issue(
            "bug dans op1",
            self.settings,
            top_k=5,
            embedder=_FakeEmbedder(),  # type: ignore[arg-type]
            llm=_ScriptedLLM(),  # type: ignore[arg-type]
        )

    def test_confidence_key_added_without_breaking_existing_keys(self) -> None:
        res = self._analyze()
        self.assertIn("confidence", res)
        self.assertIn(res["confidence"], {"high", "medium", "low"})
        # Clés historiques conservées (zéro rupture).
        for key in ("pass1", "candidates", "metrics"):
            self.assertIn(key, res)

    def test_default_anchor_yields_medium_for_rank1_hit(self) -> None:
        # Défaut : lo=0,02 / hi=0,05. Score FTS rang 1 ≈ 0,0205 → « medium ».
        res = self._analyze()
        self.assertEqual(res["confidence"], "medium")
        self.assertTrue(res["candidates"], "le candidat FTS rang 1 doit survivre")

    def test_zero_anchor_yields_high(self) -> None:
        # min_score=0 → lo=hi=0 : tout candidat présent est « high ».
        res = self._analyze(search_min_score=0.0)
        self.assertEqual(res["confidence"], "high")

    def test_min_score_above_all_candidates_empties_and_lows(self) -> None:
        # Ticket hors périmètre : aucun candidat dans la fenêtre → pas de
        # top_k de contexte + confidence « low ».
        res = self._analyze(search_min_score=0.9)
        self.assertEqual(res["confidence"], "low")
        self.assertEqual(res["candidates"], [])

    def test_max_score_window_filters_out_top_hit(self) -> None:
        res = self._analyze(search_max_score=0.01)
        self.assertEqual(res["confidence"], "low")
        self.assertEqual(res["candidates"], [])

    def test_no_thresholds_no_filtering_zero_breakage(self) -> None:
        # Défaut (None/None) : aucun filtrage, comportement historique.
        res = self._analyze()
        self.assertTrue(res["candidates"])
        self.assertEqual(res["confidence"], "medium")

    def test_medium_band_between_anchors(self) -> None:
        # lo=0,01 / hi=0,025 : le score ≈ 0,0205 tombe dans la bande.
        res = self._analyze(search_min_score=0.01)
        self.assertEqual(res["confidence"], "medium")


if __name__ == "__main__":
    unittest.main()