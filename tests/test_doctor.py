"""iacorrect doctor (P1-5) : diagnostics actionnables, jamais de crash.

Hermeticité : aucun réseau réel — détection GPU désactivée (helper partagé),
URLs LLM pointant sur un port fermé (refus de connexion immédiat), toml et
index fabriqués dans des répertoires temporaires.
"""

from __future__ import annotations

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
from iacorrect.db import connect, init_schema

_DEAD_LLM = "http://127.0.0.1:1/v1"  # port fermé : refus de connexion immédiat
_DEFAULT_MODEL = "jinaai/jina-embeddings-v2-base-code"


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    """Run cli.main() with patched argv, returning (exit_code, stdout, stderr).

    Generic harness shared with tests/test_cli_overrides.py (P1-6).
    """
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


def _make_index(
    db_path: Path,
    repo_root: Path,
    *,
    embedding_model: str = _DEFAULT_MODEL,
    symbols: int = 2,
    vectors: int | None = None,
    last_commit: str = "abc1234def5678",
) -> None:
    """Build a minimal fake index (schema + meta + rows) for doctor checks."""
    conn = connect(db_path)
    try:
        init_schema(conn)
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('repo_root', ?)",
            (str(repo_root.resolve()),),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('embedding_model', ?)",
            (embedding_model,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_indexed_commit', ?)",
            (last_commit,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO files(path, content_hash, file_role) VALUES ('a.py', 'h1', 'src')"
        )
        for i in range(symbols):
            conn.execute(
                "INSERT INTO symbols(file_path, name, symbol_type, content_hash) "
                "VALUES ('a.py', ?, 'function', 'h')",
                (f"sym{i}",),
            )
        for i in range(vectors if vectors is not None else symbols):
            conn.execute(
                "INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash) "
                "VALUES ('a.py', 'symbol', ?, 'h')",
                (str(i),),
            )
        conn.commit()
    finally:
        conn.close()


class TestDoctor(HermeticEmbeddingsMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.db = self.repo / ".iacorrect" / "index.db"
        patcher = mock.patch.dict(
            os.environ,
            {
                "IACORRECT_ROOT": str(self.tmp),
                "IACORRECT_CONFIG": "",
                "EMBEDDING_URL": "",
                "EMBEDDING_MODEL": _DEFAULT_MODEL,
                "LLM_BASE_URL": _DEAD_LLM,
                "SUMMARY_LLM_BASE_URL": _DEAD_LLM,
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run(self, *extra: str) -> tuple[int, str, str]:
        return _run_cli(["doctor", "--repo", str(self.repo), "--db", str(self.db), *extra])

    # --- index absent : échec actionnable, pas de traceback ---

    def test_missing_index_fails_with_actionable_hint(self) -> None:
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 1)
        self.assertIn("[FAIL]", out)
        self.assertIn("Base de données", out)
        self.assertIn("iacorrect index", out)
        # Pas de dépôt git dans le répertoire temporaire → avertissement.
        self.assertIn("Dépôt git", out)

    # --- chemin nominal : tout est vert (hors avertissements non bloquants) ---

    def test_happy_path_exits_zero(self) -> None:
        _make_index(self.db, self.repo)
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 0)
        self.assertIn("Bilan : 0 échec(s)", out)
        self.assertIn("2 symboles", out)
        self.assertIn("Cohérence dépôt", out)
        self.assertIn("[ OK ]", out)

    def test_json_report_is_machine_readable(self) -> None:
        _make_index(self.db, self.repo)
        code, out, _ = self._run("--json", "--no-probe")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["summary"]["fail"], 0)
        self.assertEqual(report["exit_code"], 0)
        levels = {c["level"] for c in report["checks"]}
        self.assertIn("OK", levels)
        sections = {c["section"] for c in report["checks"]}
        self.assertEqual(
            sections, {"Configuration", "Index", "Matériel", "Backends", "Environnement"}
        )
        # GPU-1 : la détection matérielle est toujours rapportée.
        gpu_checks = [c for c in report["checks"] if c["section"] == "Matériel"]
        self.assertEqual(len(gpu_checks), 1)
        self.assertEqual(gpu_checks[0]["title"], "GPU")

    # --- incohérences bloquantes (les incidents GoodFood) ---

    def test_repo_mismatch_fails(self) -> None:
        other = self.tmp / "autre-repo"
        other.mkdir()
        _make_index(self.db, other)  # index construit pour un autre dépôt
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 1)
        self.assertIn("Cohérence dépôt", out)
        self.assertIn("[FAIL]", out)
        self.assertIn("--repo", out)

    def test_embedding_mismatch_fails(self) -> None:
        _make_index(self.db, self.repo, embedding_model="remote:http://localhost:8090/v1")
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 1)
        self.assertIn("Espace vectoriel", out)
        self.assertIn("[FAIL]", out)
        self.assertIn("--force-reembed", out)

    # --- index amputé : avertissement, l'exit code reste 0 ---

    def test_incomplete_index_warns_without_failing(self) -> None:
        _make_index(self.db, self.repo, symbols=3, vectors=1)
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 0)
        self.assertIn("Complétude", out)
        self.assertIn("1/3 symboles", out)
        # Le bilan exact n'est pas figé (autres WARN possibles hors-git) :
        # on vérifie seulement qu'aucun échec n'est compté.
        self.assertIn("0 échec(s)", out)

    # --- sondes réseau (port fermé) : WARN pour les LLM, jamais de crash ---

    def test_llm_probe_warns_but_does_not_fail(self) -> None:
        _make_index(self.db, self.repo)
        code, out, _ = self._run()  # sondes actives (LLM sur port fermé)
        self.assertEqual(code, 0)
        self.assertIn("LLM principal", out)
        self.assertIn("INJOIGNABLE", out)
        # Backend embeddings CPU (détection désactivée) : pas de sonde.
        self.assertIn("CPU (fastembed)", out)

    def test_no_probe_skips_network_checks(self) -> None:
        _make_index(self.db, self.repo)
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 0)
        self.assertNotIn("INJOIGNABLE", out)

    # --- résolution de configuration visible (incident GoodFood) ---

    def test_toml_source_is_reported(self) -> None:
        toml = self.repo / "iacorrect.toml"
        toml.write_text('[llm]\nbase_url = "http://127.0.0.1:1/v1"\nmodel = "test"\n')
        _make_index(self.db, self.repo)
        code, out, _ = self._run("--no-probe")
        self.assertEqual(code, 0)
        self.assertIn("--repo (toml à côté du dépôt cible)", out)
        self.assertIn(str(toml), out)
