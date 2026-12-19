"""Unit tests for SQLite schema, read-only connections, and FTS5 tokenization."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from iacorrect.db import (
    DEFAULT_SQLITE_CACHE_KB,
    build_fts_query,
    connect,
    init_schema,
    sanitize_fts_query,
    split_identifier_tokens,
    unlink_sqlite_db,
)


class TestDbAndFts(unittest.TestCase):
    def test_split_identifier_tokens_preserves_acronyms_and_alphanum(self) -> None:
        toks_oauth = split_identifier_tokens("OAuth20Service").split()
        self.assertIn("oauth20service", toks_oauth)
        self.assertIn("oauth20", toks_oauth)
        self.assertIn("oauth", toks_oauth)
        self.assertIn("service", toks_oauth)

        toks_dpop = split_identifier_tokens("DPoPInterceptor").split()
        self.assertIn("dpop", toks_dpop)
        self.assertIn("interceptor", toks_dpop)
        self.assertNotIn("po", toks_dpop)

    def test_build_fts_query_separate_budgets_and_no_or_leak(self) -> None:
        q = build_fts_query(
            exact_terms=[
                "IdTokenValidator",
                "JWKProvider",
                "JWKSet",
                "SignatureService",
                "OAuthProtocolException",
                "DiscoveryService",
            ],
            keywords=["oidc", "jwt", "nonce", "expiration", "cache"],
        )
        for kw in ('"oidc"', '"jwt"', '"nonce"', '"expiration"', '"cache"'):
            self.assertIn(kw, q)

        sanitized = sanitize_fts_query('foo "bar" OR baz AND not near')
        terms = sanitized.split(" OR ")
        self.assertNotIn('"or"', terms)
        self.assertNotIn('"and"', terms)
        self.assertNotIn('"not"', terms)
        self.assertNotIn('"near"', terms)

    def test_sanitize_fts_query_expands_plurals(self) -> None:
        # FTS5 unicode61 has no stemming: "exclusions" must also retrieve "exclusion".
        terms = sanitize_fts_query("exclusions").split(" OR ")
        self.assertIn('"exclusions"', terms)
        self.assertIn('"exclusion"', terms)
        self.assertEqual(len(terms), 2)
        # "...ss" roots are left untouched (no false de-plural).
        self.assertEqual(sanitize_fts_query("process").split(" OR "), ['"process"'])
        self.assertEqual(sanitize_fts_query("tests").split(" OR "), ['"tests"', '"test"'])

    def test_fts5_executes_without_syntax_error_on_noisy_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.db"
            conn = connect(db_path)
            init_schema(conn, 16)
            conn.execute(
                "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, doc, body_preview, tokens) VALUES (1, 'A.java', 'A', 'run', 'void run()', '', '', 'run')"
            )
            conn.commit()
            q = sanitize_fts_query('error: "foo/bar" OR (a && b) [test]!')
            rows = conn.execute(
                "SELECT symbol_id FROM fts_symbols WHERE fts_symbols MATCH ?", (q,)
            ).fetchall()
            self.assertEqual(rows, [])
            conn.close()

    def test_read_only_connection_and_unlink_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "ro.db"
            conn = connect(db_path)
            init_schema(conn, 16)
            conn.execute("INSERT INTO meta(key, value) VALUES ('k', 'v')")
            conn.commit()
            # Simulate WAL sidecar presence
            wal_path = Path(f"{db_path}-wal")
            shm_path = Path(f"{db_path}-shm")
            wal_path.touch()
            shm_path.touch()
            conn.close()

            ro = connect(db_path, read_only=True)
            val = ro.execute("SELECT value FROM meta WHERE key='k'").fetchone()["value"]
            self.assertEqual(val, "v")
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("INSERT INTO meta(key, value) VALUES ('x', 'y')")
            ro.close()

            unlink_sqlite_db(db_path)
            self.assertFalse(db_path.exists())
            self.assertFalse(wal_path.exists())
            self.assertFalse(shm_path.exists())

    def test_connect_sets_page_cache(self) -> None:
        """connect() raises the default 2 MiB SQLite cache to 16 MiB so the
        indexing write path stops re-reading evicted B-tree pages (~111x fewer
        read syscalls measured on a synthetic workload)."""
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "cache.db")
            self.assertEqual(
                conn.execute("PRAGMA cache_size").fetchone()[0],
                -DEFAULT_SQLITE_CACHE_KB,
            )
            conn.close()

    def test_connect_cache_size_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old = os.environ.get("IACORRECT_SQLITE_CACHE_KB")
            os.environ["IACORRECT_SQLITE_CACHE_KB"] = "4096"
            try:
                conn = connect(Path(td) / "cache_env.db")
                self.assertEqual(conn.execute("PRAGMA cache_size").fetchone()[0], -4096)
                conn.close()
            finally:
                if old is None:
                    os.environ.pop("IACORRECT_SQLITE_CACHE_KB", None)
                else:
                    os.environ["IACORRECT_SQLITE_CACHE_KB"] = old


if __name__ == "__main__":
    unittest.main()
