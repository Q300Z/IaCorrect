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

    def test_v3_migration_adds_target_fqn_to_v1_db(self) -> None:
        """A v1 database (type_relations without target_fqn) is migrated in place.

        Legacy rows keep target_fqn = NULL: the graph channel falls back to the
        simple-name path; Java files get re-extracted (bumped OUTPUT_VERSIONS).
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v1.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('embedding_dim', '768')")
            conn.execute(
                "CREATE TABLE type_relations ("
                "file_path TEXT NOT NULL, source_class TEXT NOT NULL, "
                "relation TEXT NOT NULL, target_type TEXT NOT NULL, "
                "PRIMARY KEY (file_path, source_class, relation, target_type))"
            )
            conn.execute(
                "INSERT INTO type_relations VALUES ('A.java', 'A', 'calls', 'B')"
            )
            conn.execute("PRAGMA user_version = 1")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(type_relations)")}
            self.assertIn("target_fqn", cols)
            fqn = conn.execute("SELECT target_fqn FROM type_relations").fetchone()[0]
            self.assertIsNone(fqn)  # NULL => fallback simple-name au query time
            conn.close()

    def test_v4_migration_rebuilds_type_relations_for_method_granularity(self) -> None:
        """A v3 database (type_relations sans granularité méthode) est rebuildée.

        SQLite ne peut pas altérer une PRIMARY KEY en place : la table est
        reconstruite. Les lignes héritées gardent source_method = '' et
        line_start = NULL ; la nouvelle PK inclut source_method, donc deux
        méthodes appelant la même cible cohabitent au lieu de s'écraser.
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v3.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('embedding_dim', '768')")
            conn.execute(
                "CREATE TABLE type_relations ("
                "file_path TEXT NOT NULL, source_class TEXT NOT NULL, "
                "relation TEXT NOT NULL, target_type TEXT NOT NULL, "
                "target_fqn TEXT, "
                "PRIMARY KEY (file_path, source_class, relation, target_type))"
            )
            conn.execute(
                "INSERT INTO type_relations VALUES ('A.java', 'A', 'calls', 'B', 'com.acme.B')"
            )
            conn.execute("PRAGMA user_version = 3")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(type_relations)")}
            self.assertIn("source_method", cols)
            self.assertIn("line_start", cols)

            # Ligne héritée conservée : méthode vide, ligne NULL, FQN intact.
            row = conn.execute(
                "SELECT source_method, line_start, target_fqn FROM type_relations"
            ).fetchone()
            self.assertEqual(row[0], "")
            self.assertIsNone(row[1])
            self.assertEqual(row[2], "com.acme.B")

            # La PK inclut désormais source_method : deux méthodes appelant
            # la même cible produisent deux lignes distinctes.
            conn.execute(
                "INSERT INTO type_relations VALUES "
                "('A.java', 'A', 'calls', 'B', 'com.acme.B', 'm1', 10)"
            )
            conn.execute(
                "INSERT INTO type_relations VALUES "
                "('A.java', 'A', 'calls', 'B', 'com.acme.B', 'm2', 20)"
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM type_relations").fetchone()[0], 3
            )
            conn.close()

    def test_v5_migration_adds_commit_message_tables(self) -> None:
        """A v4 database gains the commits/commit_files tables (intent space).

        Les tables sont créées par la migration (bases existantes) comme par
        le bloc CREATE principal (bases neuves) ; vec_commits est porté par
        le schéma principal (vec0 exige la dimension d'embedding).
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v4.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('embedding_dim', '768')")
            conn.execute(
                "CREATE TABLE type_relations ("
                "file_path TEXT NOT NULL, source_class TEXT NOT NULL, "
                "relation TEXT NOT NULL, target_type TEXT NOT NULL, "
                "target_fqn TEXT, source_method TEXT NOT NULL DEFAULT '', "
                "line_start INTEGER, "
                "PRIMARY KEY (file_path, source_class, relation, target_type, source_method))"
            )
            conn.execute(
                "INSERT INTO type_relations VALUES ('A.java','A','calls','B','com.acme.B','m1',10)"
            )
            conn.execute("PRAGMA user_version = 4")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            self.assertIn("commits", tables)
            self.assertIn("commit_files", tables)
            self.assertIn("vec_commits", tables)
            # Ligne v4 préservée après la migration.
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM type_relations").fetchone()[0], 1
            )
            conn.close()


    def test_v6_migration_adds_commit_message_source(self) -> None:
        """A v5 database gains ``commits.source`` (provenance of the intent message).

        ``'vcs'`` for human messages (default), ``'llm'`` for opt-in drafted
        messages. Existing rows keep ``'vcs'``; the column is added idempotently.
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v5.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO meta VALUES ('embedding_dim', '768')")
            conn.execute(
                "CREATE TABLE commits ("
                "hash TEXT PRIMARY KEY, message TEXT NOT NULL, "
                "committed_at TEXT NOT NULL DEFAULT ''"
                ")"
            )
            conn.execute(
                "INSERT INTO commits VALUES ('abc123', 'feat: something', '2024-01-01T00:00:00Z')"
            )
            conn.execute("PRAGMA user_version = 5")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(commits)")}
            self.assertIn("source", cols)
            row = conn.execute(
                "SELECT message, source FROM commits WHERE hash = 'abc123'"
            ).fetchone()
            self.assertEqual(row[0], "feat: something")
            self.assertEqual(row[1], "vcs")
            conn.close()

    def test_v7_migration_replaces_file_index_with_composite(self) -> None:
        """A v6 database gains the composite vec_item_map(file_path, item_type)
        index; the single-column idx_vec_map_file is subsumed by its prefix and
        dropped. Rows survive the migration untouched.
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "v6.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "CREATE TABLE vec_item_map ("
                "item_id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "file_path TEXT NOT NULL, item_type TEXT NOT NULL, "
                "ref_id TEXT NOT NULL, content_hash TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX idx_vec_map_file ON vec_item_map(file_path)"
            )
            conn.execute(
                "INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash) "
                "VALUES ('a.md', 'symbol', '1', 'h1')"
            )
            conn.execute("PRAGMA user_version = 6")
            conn.commit()
            conn.close()

            conn = connect(db)
            init_schema(conn)
            self.assertEqual(get_schema_version(conn), SCHEMA_VERSION)
            indexes = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
            }
            self.assertIn("idx_vec_map_file_type", indexes)
            self.assertIn("idx_vec_map_type", indexes)
            self.assertNotIn("idx_vec_map_file", indexes)
            row = conn.execute(
                "SELECT file_path, item_type, ref_id FROM vec_item_map"
            ).fetchone()
            self.assertEqual((row[0], row[1], row[2]), ("a.md", "symbol", "1"))
            conn.close()


if __name__ == "__main__":
    unittest.main()
