"""Relevance guardrails: vector similarity tracking, --min-sim filter, low-relevance warning."""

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

from iacorrect import cli
from iacorrect.config import ProjectConfig, WorkspaceConfig
from iacorrect.db import connect, init_schema
from iacorrect.embeddings import pack_vector
from iacorrect.retriever import RetrievalHit


def _run(argv: list[str], stdin: str = "n\n") -> tuple[int, str, str]:
    """Run cli.main() with patched argv/stdin; return (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        mock.patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR": "off"}),  # P1-7
        mock.patch("builtins.input", mock.MagicMock(return_value=stdin.strip() or "n")),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, out.getvalue(), err.getvalue()
    return 0, out.getvalue(), err.getvalue()


class _CtlEmbedder:
    """Controllable 4-dim embedder: 'token' queries align with stored [1,0,0,0] vectors."""

    dim = 4

    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0] if "token" in text.lower() else [0.0, 1.0, 0.0, 0.0]


def _fake_make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
    api_key: str | None = None,
) -> _CtlEmbedder:
    """Drop-in replacement for iacorrect.embeddings.make_embedder in tests."""
    return _CtlEmbedder(model_name, cache_dir)


def _make_search_db(path: Path) -> None:
    """Minimal index: two 'code' files with identical unit vectors, no FTS rows."""
    conn = connect(path)
    init_schema(conn, 4)
    conn.execute(
        "INSERT INTO files(path, content_hash, file_role) VALUES (?, 'h1', 'code')", ("a.py",)
    )
    conn.execute(
        "INSERT INTO files(path, content_hash, file_role) VALUES (?, 'h2', 'code')", ("b.py",)
    )
    for item_id, fpath in ((1, "a.py"), (2, "b.py")):
        conn.execute(
            "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) "
            "VALUES (?, ?, 'symbol', '1', 'h')",
            (item_id, fpath),
        )
        conn.execute(
            "INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path) VALUES (?, ?, '1', ?)",
            (item_id, pack_vector([1.0, 0.0, 0.0, 0.0]), fpath),
        )
    conn.commit()
    conn.close()


class TestLowRelevanceRules(unittest.TestCase):
    def test_rules(self) -> None:
        thr = 0.30
        lexical = RetrievalHit(
            file_path="a.py", score=0.05, sources=["fts"], vector_similarity=0.02
        )
        self.assertFalse(cli._is_low_relevance(lexical, thr), "FTS evidence overrides similarity")
        weak = RetrievalHit(
            file_path="b.py", score=0.04, sources=["vector"], vector_similarity=0.10
        )
        self.assertTrue(cli._is_low_relevance(weak, thr))
        strong = RetrievalHit(
            file_path="c.py", score=0.09, sources=["vector"], vector_similarity=0.55
        )
        self.assertFalse(cli._is_low_relevance(strong, thr))
        graph_only = RetrievalHit(
            file_path="d.py", score=0.01, sources=["co_changes"], vector_similarity=None
        )
        self.assertTrue(cli._is_low_relevance(graph_only, thr), "no direct evidence => weak")


class TestDbPathEnvPriority(unittest.TestCase):
    def test_env_overrides_toml_unless_respect_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = WorkspaceConfig(
                root_dir=root,
                data_dir=root / "data",
                cache_dir=root / ".cache",
                llm_base_url="http://x/v1",
                llm_model="m",
                embedding_model="e",
                projects={"mineur": ProjectConfig(name="mineur", path=root)},
            )
            override = root / "custom.db"
            with mock.patch.dict(os.environ, {"IACORRECT_DB_PATH": str(override)}):
                s = ws.settings_for_project("mineur")
                self.assertEqual(s.db_path, override.resolve())
                s2 = ws.settings_for_project("mineur", respect_db_env=False)
                self.assertEqual(s2.db_path, (root / "data" / "mineur.db").resolve())

    def test_warn_helper_multi_project_only(self) -> None:
        multi = argparse.Namespace(all_projects=True, with_deps=False)
        single = argparse.Namespace(all_projects=False, with_deps=False)
        err = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"IACORRECT_DB_PATH": "/somewhere.db"}),
            redirect_stderr(err),
        ):
            cli._warn_db_env_ignored(multi)
            self.assertIn("ignoré", err.getvalue())
            err2 = io.StringIO()
            with redirect_stderr(err2):
                cli._warn_db_env_ignored(single)
            self.assertEqual(err2.getvalue(), "")


class TestSearchRelevanceCli(unittest.TestCase):
    def _search(self, td: Path, extra: list[str]) -> tuple[int, str, str]:
        db = td / "index.db"
        _make_search_db(db)
        # --no-reindex: these tests probe search relevance output against a
        # hand-built DB; the default freshness gate would re-index and clobber it.
        argv = ["search", *extra, "--no-reindex", "--repo", str(td), "--db", str(db)]
        old_cwd = os.getcwd()
        os.chdir(td)  # hermetic: no iacorrect.toml picked up from the project repo
        try:
            with mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder):
                return _run(argv)
        finally:
            os.chdir(old_cwd)

    def test_junk_query_warns_low_relevance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, out, err = self._search(Path(td), ["zzzquinelignore123"])
            self.assertEqual(code, 0)
            self.assertIn("Aucun résultat fortement pertinent", err)
            self.assertIn("--min-sim", err)
            self.assertEqual(out.count("a.py") + out.count("b.py"), 2, "results still shown")

    def test_min_sim_filters_weak_hits(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, out, err = self._search(
                Path(td), ["zzzquinelignore123", "--min-sim", "0.99", "--json"]
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out), [], "all weak hits filtered")
            self.assertIn("faible pertinence filtré(s)", err)

    def test_min_sim_empty_result_message_is_relevance_specific(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, out, _err = self._search(Path(td), ["zzzquinelignore123", "--min-sim", "0.99"])
            self.assertEqual(code, 0)
            self.assertIn("au-dessus du seuil --min-sim 0.99", out)
            self.assertNotIn("Astuce : relancez avec --include-tests", out)

    def test_strong_hit_no_warning_and_similarity_in_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, out, err = self._search(Path(td), ["token refresh", "--json"])
            self.assertEqual(code, 0)
            self.assertNotIn("Aucun résultat fortement pertinent", err)
            payload = json.loads(out)
            self.assertTrue(payload)
            for item in payload:
                self.assertAlmostEqual(item["vector_similarity"], 1.0, places=3)

    def test_text_output_shows_similarity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            code, out, _ = self._search(Path(td), ["token refresh"])
            self.assertEqual(code, 0)
            self.assertIn("sim=1.00", out)

    def test_min_sim_out_of_range_rejected(self) -> None:
        code, _, err = _run(["search", "foo", "--min-sim", "2.0"])
        self.assertEqual(code, 2)
        self.assertIn("entre 0.0 et 1.0", err)


class TestSummarizeConfirmation(unittest.TestCase):
    def test_confirmation_shows_overridden_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            old_cwd = os.getcwd()
            os.chdir(td)  # hermetic: Settings.from_toml() must not read the project toml
            try:
                code, _, err = _run(
                    [
                        "index",
                        "--summarize",
                        "--summary-url",
                        "http://127.0.0.1:9/v1",
                        "--summary-model",
                        "qwen4-35b",
                        "--repo",
                        str(repo),
                        "--db",
                        str(repo / "index.db"),
                    ],
                    stdin="n\n",
                )
            finally:
                os.chdir(old_cwd)
            self.assertEqual(code, 0)
            self.assertIn("http://127.0.0.1:9/v1", err, "override endpoint must be displayed")
            self.assertIn("qwen4-35b", err)
            self.assertIn("Opération annulée", err)
            self.assertNotIn("localhost:11434", err, "stale default endpoint must not be shown")


if __name__ == "__main__":
    unittest.main()
