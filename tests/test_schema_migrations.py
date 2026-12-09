"""Schema versioning / migration tests (PRAGMA user_version).

init_schema() now stamps the database with SCHEMA_VERSION and applies pending
migrations in order, so future schema changes (ALTER TABLE etc.) no longer
require manual migration or index destruction.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from iacorrect.db import (
    _MIGRATIONS,
    SCHEMA_VERSION,
    connect,
    get_schema_version,
    init_schema,
)


class TestSchemaVersioning(unittest.TestCase):
    def test_all_versions_have_a_migration(self) -> None:
        for version in range(1, SCHEMA_VERSION + 1):
            self.assertIn(version, _MIGRATIONS)

    def test_fresh_db_is_stamped(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "fresh.db")
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            conn.close()

    def test_legacy_db_without_version_is_migrated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "legacy.db"
            # Simulate a pre-versioning database: tables exist, user_version = 0.
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('embedding_dim', '768')")
            conn.commit()
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
            conn.close()

            conn = connect(db)
            init_schema(conn)  # must not fail on existing meta table
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            conn.close()

    def test_newer_db_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "future.db")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
            conn.commit()
            with self.assertRaises(RuntimeError):
                init_schema(conn)
            conn.close()

    def test_migrations_are_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "idem.db")
            init_schema(conn)
            init_schema(conn)  # second call: no pending migration, no error
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            conn.close()

    def test_v2_migration_adds_extractor_version_to_v1_db(self) -> None:
        """A v1 database (files table without extractor_version) is migrated in place.

        Legacy rows keep extractor_version = NULL, which the indexer treats as
        stale (forces re-extraction with the current extractor logic).
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v1.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "CREATE TABLE files ("
                "path TEXT PRIMARY KEY, content_hash TEXT NOT NULL, "
                "language TEXT, file_role TEXT, package_name TEXT, "
                "class_skeleton TEXT, summary TEXT, updated_at TEXT)"
            )
            conn.execute("INSERT INTO files(path, content_hash) VALUES ('src/old.js', 'h1')")
            conn.execute("PRAGMA user_version = 1")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
            self.assertIn("extractor_version", cols)
            version = conn.execute("SELECT extractor_version FROM files").fetchone()[0]
            self.assertIsNone(version)  # NULL => stale => re-extracted
            conn.close()


if __name__ == "__main__":
    unittest.main()
