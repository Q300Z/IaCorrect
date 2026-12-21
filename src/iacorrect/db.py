"""SQLite + FTS5 + sqlite-vec database management and query helpers."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import sqlite_vec


class IndexLockedError(RuntimeError):
    """Raised when the database file is held by another process and cannot be replaced.

    Carries an actionable message (printed as-is by the CLI, like CliError) — on
    Windows this is the WinError 32 sharing-violation case.
    """


_CAMEL_RE_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_RE_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_ALPHA_NUM_RE = re.compile(r"([A-Za-z]+)([0-9]+)")
_TOKEN_RE = re.compile(r"[0-9A-Za-zÀ-ÖØ-öø-ÿ_]+")

_STOPWORDS = frozenset(
    {
        "of",
        "in",
        "to",
        "by",
        "is",
        "on",
        "at",
        "as",
        "an",
        "the",
        "and",
        "or",
        "not",
        "near",
        "for",
        "with",
        "from",
        "that",
        "this",
        "into",
        "when",
        "where",
        "have",
        "has",
        "are",
        "was",
        "les",
        "des",
        "une",
        "est",
        "dans",
        "pour",
        "avec",
        "sur",
        "par",
        "qui",
        "que",
        "pas",
        "plus",
        "lors",
        "son",
        "ses",
        "aux",
        "du",
        "de",
        "la",
        "le",
        "un",
        "et",
        "en",
        "ou",
        "si",
        "ne",
    }
)

_GENERIC_CODE_NOISE = frozenset(
    {
        "get",
        "set",
        "add",
        "put",
        "new",
        "run",
        "impl",
        "org",
        "com",
        "java",
        "main",
        "src",
        "string",
        "void",
        "public",
        "private",
        "protected",
        "return",
    }
)


def unlink_sqlite_db(db_path: Path, attempts: int = 3, delay: float = 1.0) -> None:
    """Remove SQLite DB file and its WAL/SHM sidecar files if present.

    Retries with backoff: transient locks (antivirus scan, file indexer) are
    common on Windows, where a single failed attempt surfaces as WinError 32
    (ERROR_SHARING_VIOLATION). When every attempt fails, raises IndexLockedError
    with actionable guidance instead of a raw traceback.
    """
    last_exc: OSError | None = None
    for attempt in range(1, attempts + 1):
        try:
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{db_path}{suffix}")
                if p.exists():
                    p.unlink()
            return
        except OSError as exc:
            last_exc = exc
            if attempt < attempts:
                time.sleep(delay)
    raise IndexLockedError(
        f"Impossible de supprimer la base de données : {db_path}\n"
        f"  Dernière erreur : {last_exc}\n"
        "  Le fichier est verrouillé par un autre processus (Windows WinError 32).\n"
        "  Causes probables : une autre commande iacorrect en cours (index/search),\n"
        "  un agent, ou un antivirus qui analyse le fichier.\n"
        "  Actions : terminez les processus iacorrect ouverts puis relancez,\n"
        "  ou excluez ce chemin de l'analyse antivirus."
    ) from last_exc


def reset_index_db(db_path: Path) -> None:
    """Reinitialize an existing index in place: drop every table (data removed).

    Preferred over deleting the file when a full rebuild is needed: SQLite
    honors busy_timeout (10 s) on the lock it takes, so a concurrent read-only
    ``search`` can finish instead of tripping a Windows sharing violation on
    file deletion (WinError 32). Falls back to file deletion (with retries)
    when the file cannot be opened at all (e.g. corrupted database).
    """
    try:
        conn = connect(db_path)
    except sqlite3.Error:
        conn = None
    if conn is None:
        unlink_sqlite_db(db_path)
        return
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        for name in tables:
            conn.execute(f'DROP TABLE IF EXISTS "{name}"')
        conn.commit()
    except sqlite3.Error:
        # Half-dropped at worst; deleting the file is the safe recovery.
        # Close first: on Windows an open handle would block the unlink.
        with contextlib.suppress(sqlite3.Error):
            conn.close()
        unlink_sqlite_db(db_path)
        return
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()


#: Default SQLite page cache in KiB. The built-in default (2 MiB) thrashes on
#: the hundreds-of-MiB working sets produced by indexing: every INSERT then
#: re-reads B-tree pages evicted between writes (~250 page reads per embedded
#: symbol on a synthetic 3k-symbol workload; 111x fewer reads and 3.5x faster
#: write phase at 16 MiB, which is already on the improvement plateau).
#: Override with the IACORRECT_SQLITE_CACHE_KB environment variable.
DEFAULT_SQLITE_CACHE_KB = 16 * 1024


def _sqlite_cache_kb() -> int:
    """Page cache size (KiB) for new connections; env-overridable, floored."""
    raw = os.environ.get("IACORRECT_SQLITE_CACHE_KB", "").strip()
    try:
        kb = int(raw) if raw else DEFAULT_SQLITE_CACHE_KB
    except ValueError:
        kb = DEFAULT_SQLITE_CACHE_KB
    return max(256, kb)


def _wal_file_active(db_path: Path) -> bool:
    """True si un WAL non vide traîne à côté de la base (frames committées
    potentially invisibles pour un lecteur ``immutable=1``)."""
    try:
        return Path(str(db_path) + "-wal").stat().st_size > 0
    except OSError:
        return False


def connect(
    db_path: Path, read_only: bool = False, immutable: bool = False
) -> sqlite3.Connection:
    """Open SQLite connection with busy_timeout, WAL mode (rw), foreign keys,
    page cache tuning, and sqlite-vec.

    ``immutable`` (P1.7, lecture seule uniquement) : ajoute ``immutable=1`` à
    l'URI — SQLite traite alors le fichier comme strictement statique (aucun
    ``-shm``/``-wal`` à créer, montage 100 % en lecture, pas de contention
    entre workers parallèles). Comme un lecteur ``immutable=1`` ignore les
    frames WAL committées mais non checkpointées, le drapeau est rétrogradé
    vers ``mode=ro`` dès qu'un WAL actif est détecté (:func:`_wal_file_active`).
    """
    if read_only:
        uri = f"file:{db_path}?mode=ro"
        if immutable and not _wal_file_active(db_path):
            uri += "&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA cache_size=-{_sqlite_cache_kb()}")
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn


#: Current schema version. Bump this AND add a migration entry in _MIGRATIONS
#: when the schema changes (ALTER TABLE etc.); existing databases are migrated
#: in order on the next init_schema() call.
SCHEMA_VERSION = 8


def get_schema_version(conn: sqlite3.Connection) -> int:
    """Return the database schema version (PRAGMA user_version; 0 = pre-versioning)."""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def _migrate_v1_baseline(conn: sqlite3.Connection) -> None:
    """v1 baseline: the CREATE TABLE IF NOT EXISTS schema above. No-op body.

    Future migrations look like:
        def _migrate_v2_add_column(conn): conn.execute("ALTER TABLE files ADD COLUMN ...")
    """


def _migrate_v2_add_extractor_version(conn: sqlite3.Connection) -> None:
    """v2: files.extractor_version — extractor-output versioning.

    Existing rows stay NULL, which the indexer treats as stale: those files
    are re-extracted on the next incremental run (span/symbol fixes then
    propagate to databases built with older extractor logic). Idempotent:
    fresh databases already have the column via CREATE TABLE.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
    if "extractor_version" not in cols:
        conn.execute("ALTER TABLE files ADD COLUMN extractor_version INTEGER")


def _migrate_v3_add_type_relation_fqn(conn: sqlite3.Connection) -> None:
    """v3: type_relations.target_fqn — resolved FQN of `calls` targets.

    Existing rows keep NULL (the graph channel falls back to the simple-name
    path); Java files are re-extracted on the next run thanks to the bumped
    OUTPUT_VERSIONS. Idempotent: fresh databases already have the column via
    CREATE TABLE.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(type_relations)")}
    if "target_fqn" not in cols:
        conn.execute("ALTER TABLE type_relations ADD COLUMN target_fqn TEXT")


def _migrate_v4_calls_method_granularity(conn: sqlite3.Connection) -> None:
    """v4: method-level granularity for `calls` relations.

    Adds ``source_method`` (enclosing method name, NOT NULL DEFAULT '') and
    ``line_start`` (first call-site line, nullable, outside the PK), and
    extends the primary key with ``source_method`` so that distinct methods
    calling the same target no longer collapse into a single row. SQLite
    cannot alter a primary key in place, so the table is rebuilt. Existing
    rows keep ``source_method = ''`` and ``line_start = NULL`` (class-level
    history); Java files are re-extracted on the next run thanks to the
    bumped OUTPUT_VERSIONS. Idempotent: fresh databases already have the new
    schema via CREATE TABLE.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(type_relations)")}
    if "source_method" in cols:
        return
    conn.execute(
        """
        CREATE TABLE type_relations_v4 (
            file_path TEXT NOT NULL,
            source_class TEXT NOT NULL,
            relation TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_fqn TEXT,
            source_method TEXT NOT NULL DEFAULT '',
            line_start INTEGER,
            PRIMARY KEY (file_path, source_class, relation, target_type, source_method)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO type_relations_v4 (
            file_path, source_class, relation, target_type, target_fqn,
            source_method, line_start
        )
        SELECT file_path, source_class, relation, target_type, target_fqn, '', NULL
        FROM type_relations
        """
    )
    conn.execute("DROP TABLE type_relations")
    conn.execute("ALTER TABLE type_relations_v4 RENAME TO type_relations")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_type_rel_target ON type_relations(target_type)"
    )


def _migrate_v5_commit_messages(conn: sqlite3.Connection) -> None:
    """v5: commit-message 'change intent' space.

    Adds the relational side of the new channel: ``commits`` (one row per
    historical commit: hash, message = the change intent, date) and
    ``commit_files`` (files each commit touched). The vector side
    (``vec_commits``) is created by the main schema block because vec0
    requires the embedding dimension; commit vectors are mapped through
    ``vec_item_map`` with ``item_type = 'commit'`` and ``file_path = ''``
    (commits are immutable history, never deleted per-file). Idempotent:
    fresh databases already have these tables via CREATE TABLE.
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS commits (
            hash TEXT PRIMARY KEY,
            message TEXT NOT NULL,
            committed_at TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS commit_files (
            commit_hash TEXT NOT NULL,
            file_path TEXT NOT NULL,
            PRIMARY KEY (commit_hash, file_path)
        );
        CREATE INDEX IF NOT EXISTS idx_commit_files_path ON commit_files(file_path);
        """
    )


def _migrate_v6_commit_message_source(conn: sqlite3.Connection) -> None:
    """v6: ``commits.source`` — provenance of the change-intent message.

    ``'vcs'`` (default): the message was written by a human in the VCS.
    ``'llm'``: the message was drafted by the LLM (opt-in
    ``index --generate-commit-messages``) from the indexed context of the
    files the commit touched, for commits whose VCS message is empty.
    Idempotent: fresh databases already have the column via CREATE TABLE.
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(commits)")}
    if "source" not in cols:
        conn.execute("ALTER TABLE commits ADD COLUMN source TEXT NOT NULL DEFAULT 'vcs'")


def _migrate_v7_vec_map_composite_index(conn: sqlite3.Connection) -> None:
    """A v6 database gains the composite ``vec_item_map(file_path, item_type)``
    index, replacing the single-column ``idx_vec_map_file``.

    Every file-scoped lookup pairs ``file_path`` with ``item_type``; the
    composite index answers them with a single equality probe, where the
    planner could otherwise pick the low-selectivity ``idx_vec_map_type``
    (3 distinct values over 60k+ rows) and then scan the vec0 table per
    candidate row. The single-column index is subsumed by the composite
    prefix (leftmost ``file_path``) and dropped; rows survive untouched.
    """
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_vec_map_file_type "
        "ON vec_item_map(file_path, item_type)"
    )


def _migrate_v8_doc_meta(conn: sqlite3.Connection) -> None:
    """v8 : table ``doc_meta`` — métadonnées de frontmatter YAML (Lot F1).

    Une ligne par fichier Markdown porteur d'un en-tête ``---`` :
    ``title``/``source``/``description`` (champs connus), ``guide``/
    ``chapter`` (hiérarchie documentaire reconstruite depuis le chemin :
    premier puis second segment), ``extra_json`` (clés supplémentaires).
    Les bases fraîches la créent déjà via ``init_schema`` ; cette migration
    ne rattrape que les bases antérieures. Idempotente.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS doc_meta (
            file_path TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            description TEXT,
            guide TEXT,
            chapter TEXT,
            extra_json TEXT
        )
        """
    )
    conn.execute("DROP INDEX IF EXISTS idx_vec_map_file")


#: Ordered migrations keyed by target version (applied 1-based, in order).
_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    1: _migrate_v1_baseline,
    2: _migrate_v2_add_extractor_version,
    3: _migrate_v3_add_type_relation_fqn,
    4: _migrate_v4_calls_method_granularity,
    5: _migrate_v5_commit_messages,
    6: _migrate_v6_commit_message_source,
    7: _migrate_v7_vec_map_composite_index,
    8: _migrate_v8_doc_meta,
}


def init_schema(conn: sqlite3.Connection, embedding_dim: int = 768) -> None:
    """Create all relational, FTS5, and separated vec0 tables if they do not exist,
    then apply any pending schema migrations (PRAGMA user_version)."""
    conn.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT
        );

        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            content_hash TEXT NOT NULL,
            extractor_version INTEGER,
            language TEXT,
            file_role TEXT,
            package_name TEXT,
            class_skeleton TEXT,
            summary TEXT,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS doc_meta (
            file_path TEXT PRIMARY KEY,
            title TEXT,
            source TEXT,
            description TEXT,
            guide TEXT,
            chapter TEXT,
            extra_json TEXT
        );

        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            parent_name TEXT,
            name TEXT NOT NULL,
            symbol_type TEXT NOT NULL,
            signature TEXT,
            doc TEXT,
            body_preview TEXT,
            start_line INTEGER,
            end_line INTEGER,
            content_hash TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_file ON symbols(file_path);

        CREATE TABLE IF NOT EXISTS file_imports (
            file_path TEXT NOT NULL,
            imported_symbol TEXT NOT NULL,
            PRIMARY KEY (file_path, imported_symbol)
        );
        CREATE INDEX IF NOT EXISTS idx_imports_symbol ON file_imports(imported_symbol);

        CREATE TABLE IF NOT EXISTS type_relations (
            file_path TEXT NOT NULL,
            source_class TEXT NOT NULL,
            relation TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_fqn TEXT,
            source_method TEXT NOT NULL DEFAULT '',
            line_start INTEGER,
            PRIMARY KEY (file_path, source_class, relation, target_type, source_method)
        );
        CREATE INDEX IF NOT EXISTS idx_type_rel_target ON type_relations(target_type);

        CREATE TABLE IF NOT EXISTS ui_strings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            line INTEGER,
            kind TEXT,
            key TEXT,
            text TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ui_strings_file ON ui_strings(file_path);

        CREATE TABLE IF NOT EXISTS co_changes (
            file_a TEXT NOT NULL,
            file_b TEXT NOT NULL,
            weight INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (file_a, file_b)
        );
        CREATE INDEX IF NOT EXISTS idx_co_changes_b ON co_changes(file_b);

        CREATE TABLE IF NOT EXISTS commits (
            hash TEXT PRIMARY KEY,
            message TEXT NOT NULL,
            committed_at TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'vcs'
        );

        CREATE TABLE IF NOT EXISTS commit_files (
            commit_hash TEXT NOT NULL,
            file_path TEXT NOT NULL,
            PRIMARY KEY (commit_hash, file_path)
        );
        CREATE INDEX IF NOT EXISTS idx_commit_files_path ON commit_files(file_path);

        CREATE VIRTUAL TABLE IF NOT EXISTS fts_symbols USING fts5(
            symbol_id UNINDEXED,
            file_path,
            parent_name,
            name,
            signature,
            doc,
            body_preview,
            tokens
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS fts_files USING fts5(
            file_path,
            package_name,
            summary,
            skeleton
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS fts_ui USING fts5(
            file_path,
            kind UNINDEXED,
            key,
            text
        );

        CREATE TABLE IF NOT EXISTS vec_item_map (
            item_id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            item_type TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            content_hash TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_vec_map_file_type ON vec_item_map(file_path, item_type);
        CREATE INDEX IF NOT EXISTS idx_vec_map_type ON vec_item_map(item_type);

        CREATE VIRTUAL TABLE IF NOT EXISTS vec_symbols USING vec0(
            item_id INTEGER PRIMARY KEY,
            embedding float[{embedding_dim}] distance_metric=cosine,
            +ref_id TEXT,
            +file_path TEXT
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS vec_summaries USING vec0(
            item_id INTEGER PRIMARY KEY,
            embedding float[{embedding_dim}] distance_metric=cosine,
            +ref_id TEXT,
            +file_path TEXT
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS vec_commits USING vec0(
            item_id INTEGER PRIMARY KEY,
            embedding float[{embedding_dim}] distance_metric=cosine,
            +ref_id TEXT
        );
        """
    )
    conn.commit()

    current = get_schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version {current} is newer than supported version "
            f"{SCHEMA_VERSION}; upgrade IaCorrect."
        )
    for version in range(current + 1, SCHEMA_VERSION + 1):
        _MIGRATIONS[version](conn)
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()


def _split_single_identifier(raw_tok: str) -> list[str]:
    """Split an identifier preserving acronyms like DPoP, OAuth2, OAuth20, JWK."""
    if not raw_tok:
        return []
    norm = raw_tok.replace("DPoP", "Dpop").replace("OAuth", "Oauth")
    s = _CAMEL_RE_2.sub(r"\1 \2", norm)
    s = _CAMEL_RE_1.sub(r"\1 \2", s)
    s = s.replace("_", " ").replace(".", " ").replace("/", " ").replace("-", " ")

    out: list[str] = []
    for part in _TOKEN_RE.findall(s):
        low = part.lower()
        if len(low) >= 2:
            out.append(low)
        m = _ALPHA_NUM_RE.match(part)
        if m and len(m.group(1)) >= 3:
            out.append(m.group(1).lower())
    return out


def split_identifier_tokens(text: str) -> str:
    """Split CamelCase, snake_case, acronyms, and dot paths into unique lowercase tokens."""
    if not text:
        return ""
    seen: set[str] = set()
    unique: list[str] = []
    for raw_tok in _TOKEN_RE.findall(text):
        low = raw_tok.lower()
        if len(low) >= 2 and low not in seen:
            seen.add(low)
            unique.append(low)
        for sub in _split_single_identifier(raw_tok):
            if sub not in seen:
                seen.add(sub)
                unique.append(sub)
    return " ".join(unique)


def _extract_query_tokens(raw: str, max_terms: int) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()
    for raw_tok in _TOKEN_RE.findall(raw):
        low = raw_tok.lower()
        if len(low) >= 2 and low not in _STOPWORDS and low not in seen:
            seen.add(low)
            candidates.append(low)
        for sub in _split_single_identifier(raw_tok):
            if len(sub) >= 2 and sub not in _STOPWORDS and sub not in seen:
                seen.add(sub)
                candidates.append(sub)

    non_noise = [t for t in candidates if t not in _GENERIC_CODE_NOISE]
    chosen = non_noise if non_noise else candidates
    return chosen[:max_terms]


def _depluralize(token: str) -> str | None:
    """Crude singular for OR-expansion: ``exclusions`` -> ``exclusion``.

    FTS5 ``unicode61`` matches exact tokens only (no stemming), so a plural query
    term never matches a singular document (and vice versa). Adding the de-plural
    form bridges that gap. Conservative rules so we never invent noise: only tokens
    long enough that a trailing ``s`` is likely an inflection, never ``...ss`` roots.
    A wrong de-plural (``status`` -> ``statu``) is harmless — it matches nothing.
    """
    if len(token) >= 5 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return None


def sanitize_fts_query(raw: str, max_terms: int = 28) -> str:
    """Convert raw text/keywords into a safe FTS5 OR query.

    Each token is matched exactly, and plural tokens additionally contribute their
    crude singular so ``exclusions`` also retrieves ``exclusion``.
    """
    if not raw:
        return ""
    tokens = _extract_query_tokens(raw, max_terms=max_terms)
    expanded: list[str] = []
    for t in tokens:
        expanded.append(t)
        singular = _depluralize(t)
        if singular is not None and singular not in expanded:
            expanded.append(singular)
    return " OR ".join(f'"{t}"' for t in expanded)


def build_fts_query(
    exact_terms: list[str],
    keywords: list[str],
    max_exact: int = 12,
    max_keywords: int = 16,
) -> str:
    """Build a balanced FTS5 OR query preserving all full exact_terms before CamelCase sub-tokens."""
    full_exact: list[str] = []
    sub_exact: list[str] = []
    seen_exact: set[str] = set()

    for term in exact_terms:
        for raw_tok in _TOKEN_RE.findall(term):
            low = raw_tok.lower()
            if (
                len(low) >= 2
                and low not in _STOPWORDS
                and low not in _GENERIC_CODE_NOISE
                and low not in seen_exact
            ):
                seen_exact.add(low)
                full_exact.append(low)
            for sub in _split_single_identifier(raw_tok):
                if (
                    len(sub) >= 2
                    and sub not in _STOPWORDS
                    and sub not in _GENERIC_CODE_NOISE
                    and sub not in seen_exact
                ):
                    seen_exact.add(sub)
                    sub_exact.append(sub)

    exact_toks = (full_exact + sub_exact)[: max(max_exact, len(full_exact))]
    kw_toks = _extract_query_tokens(" ".join(keywords), max_terms=max_keywords)

    seen: set[str] = set()
    merged: list[str] = []
    for t in [*exact_toks, *kw_toks]:
        if t not in seen:
            seen.add(t)
            merged.append(t)
    return " OR ".join(f'"{t}"' for t in merged)
