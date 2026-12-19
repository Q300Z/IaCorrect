"""Incremental & full repository indexer (Modular Extractors + FTS5 + sqlite-vec + Git/SVN co-changes)."""

from __future__ import annotations

import contextlib
import fnmatch
import itertools
import json
import logging
import os
import re
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from iacorrect.config import Settings, effective_embedding_model
from iacorrect.db import connect, init_schema, reset_index_db, split_identifier_tokens
from iacorrect.embeddings import make_embedder, pack_vector
from iacorrect.extractors import (
    ExtractedSymbol,
    FileExtraction,
    expected_version_for,
    extract_file,
    get_extractor,
)
from iacorrect.llm import LLMClient
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol, LLMClientProtocol
from iacorrect.vcs import CommitRecord, VcsBackend, detect_vcs

logger = logging.getLogger(__name__)


class EmbeddingModelMismatchError(RuntimeError):
    """Raised when the configured embedding model differs from the indexed one.

    Rebuilding in that case would silently drop every existing vector, so the
    indexer refuses to proceed unless the caller explicitly opts in with
    ``--force-reembed`` (P0-2, post-incident 2026-12-18).
    """

    def __init__(
        self,
        previous_model: str,
        previous_dim: object,
        current_model: str,
        current_dim: int,
    ) -> None:
        self.previous_model = previous_model
        self.previous_dim = previous_dim
        self.current_model = current_model
        self.current_dim = current_dim
        super().__init__(
            f"L'index a été construit avec le modèle d'embedding "
            f"'{previous_model}' ({previous_dim} dims), mais la configuration "
            f"courante utilise '{current_model}' ({current_dim} dims).\n"
            "  Un rebuild complet recalculerait TOUS les vecteurs et rendrait "
            "l'index actuel obsolète.\n"
            "  Options :\n"
            "    - réaligner la configuration sur le modèle de l'index "
            "(--embedding-url / [embeddings].base_url / IACORRECT_EMBEDDING_MODEL) ;\n"
            "    - reconstruire explicitement : iacorrect index --force-reembed "
            "(ou --full)."
        )


def _index_meta_snapshot(db_path: Path) -> dict[str, str] | None:
    """Lire la table meta en lecture seule ; None si absent ou illisible."""
    try:
        conn = connect(db_path, read_only=True)
    except sqlite3.Error:
        return None
    try:
        return {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _preflight_full_rebuild(
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    emb_dim: int,
    full: bool,
    force_reembed: bool,
) -> bool:
    """Décision en lecture seule : ce run doit-il reconstruire depuis zéro ?

    Miroir des gardes de :func:`_open_index_db`, sans rien toucher à l'index,
    pour que :func:`index_repository` puisse rediriger un rebuild complet vers
    une base temporaire (swap atomique, P0-3). Même règle :

    - ``--full`` explicite -> rebuild ;
    - meta illisible/absente -> rebuild ;
    - changement de modèle/dimension d'embedding -> fail-fast sauf
      ``force_reembed`` ;
    - changement d'identité du dépôt (``svn switch``, repo échangé) -> rebuild ;
    - historique non linéaire ou rollback -> rebuild.
    """
    if full:
        return True
    if not settings.db_path.exists():
        return False
    meta = _index_meta_snapshot(settings.db_path)
    if meta is None:
        logger.warning("Index meta illisible (%s) ; rebuild complet.", settings.db_path)
        return True
    prev_model = meta.get("embedding_model")
    prev_dim = meta.get("embedding_dim")
    current_model = effective_embedding_model(settings)
    if (prev_model and prev_model != current_model) or (
        prev_dim and int(prev_dim) != emb_dim
    ):
        if not force_reembed:
            raise EmbeddingModelMismatchError(
                prev_model or "?",
                prev_dim or "?",
                current_model,
                emb_dim,
            )
        logger.warning(
            "Embedding model changed (%s/%s -> %s/%s); --force-reembed given, full rebuild.",
            prev_model,
            prev_dim,
            current_model,
            emb_dim,
        )
        return True
    prev_identity = meta.get("repo_identity")
    identity = vcs.repository_identity()
    if prev_identity and prev_identity != identity:
        logger.info(
            "Repository identity changed (%s -> %s); full rebuild.",
            prev_identity,
            identity,
        )
        return True
    last_rev = meta.get("last_indexed_commit")
    if last_rev and last_rev != head_rev and vcs.needs_full_rebuild(last_rev, head_rev):
        logger.info(
            "Non-linear history or rollback (%s -> %s); rebuilding index.", last_rev, head_rev
        )
        return True
    return False


def _sqlite_sidecars(path: Path) -> list[Path]:
    """Fichiers SQLite d'une base : principal + WAL/SHM."""
    return [path, *[path.with_name(path.name + s) for s in ("-wal", "-shm")]]


def _rebuild_tmp_path(db_path: Path) -> Path:
    """Base temporaire d'un rebuild complet (nom caché + pid, répertoire parent)."""
    return db_path.with_name(f".{db_path.name}.rebuild-{os.getpid()}.tmp")


def _cleanup_stale_rebuilds(db_path: Path) -> None:
    """Supprimer les bases temporaires laissées par des rebuilds interrompus."""
    pattern = f".{db_path.name}.rebuild-*.tmp*"
    for stale in db_path.parent.glob(pattern):
        for part in _sqlite_sidecars(stale):
            with contextlib.suppress(OSError):
                part.unlink(missing_ok=True)


def _discard_rebuild(tmp_path: Path) -> None:
    """Détruire une base temporaire de rebuild (main + sidecars), best-effort."""
    for part in _sqlite_sidecars(tmp_path):
        try:
            part.unlink(missing_ok=True)
        except OSError:
            logger.warning("Impossible de supprimer l'index temporaire %s", part)


def _quiesce_wal(db_path: Path) -> None:
    """Checkpoint + suppression des sidecars WAL de db_path (best-effort).

    Garantit qu'après le swap, la base échangée n'est pas associée à un
    ``-wal``/``-shm`` orphelin d'un run précédent interrompu.
    """
    sidecars = [db_path.with_name(db_path.name + s) for s in ("-wal", "-shm")]
    if not any(p.exists() for p in sidecars):
        return
    try:
        conn = connect(db_path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    for p in sidecars:
        with contextlib.suppress(OSError):
            p.unlink(missing_ok=True)


def _swap_rebuilt_db(tmp_path: Path, final_path: Path) -> None:
    """Remplacer atomiquement final_path par tmp_path (``os.replace``).

    Sous Windows, un lecteur concurrent peut bloquer le remplacement : courte
    série de reprises, puis échec explicite avec les instructions de rattrapage
    manuel. L'index original n'est jamais perdu : il reste en place tant que le
    swap n'a pas réussi.
    """
    _quiesce_wal(final_path)
    last_error: OSError | None = None
    for attempt in range(5):
        try:
            os.replace(tmp_path, final_path)
            _discard_rebuild(tmp_path)  # sidecars tmp résiduels, s'il en reste
            return
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.3 * (attempt + 1))
    raise RuntimeError(
        "Rebuild complet réussi mais l'ancien index n'a pas pu être remplacé "
        f"({last_error}).\n"
        f"  Le nouvel index se trouve ici : {tmp_path}\n"
        f"  Dès qu'aucun processus n'utilise l'ancien index, terminez avec :\n"
        f"    mv -f {tmp_path} {final_path}   (Windows : Move-Item -Force)"
    )


def _is_git_ignored(repo_dir: Path, rel_path: str) -> bool:
    """Check whether rel_path is ignored by .gitignore (via git check-ignore or fnmatch fallback)."""
    if (repo_dir / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "check-ignore", "-q", "--", rel_path],
            capture_output=True,
        )
        return res.returncode == 0
    gi = repo_dir / ".gitignore"
    if not gi.is_file():
        return False
    norm = rel_path.replace("\\", "/")
    for raw in gi.read_text(encoding="utf-8", errors="replace").splitlines():
        pat = raw.strip()
        if not pat or pat.startswith("#") or pat.startswith("!"):
            continue
        pat_clean = pat.lstrip("/").rstrip("/")
        if (
            fnmatch.fnmatch(norm, pat_clean)
            or fnmatch.fnmatch(Path(norm).name, pat_clean)
            or norm.startswith(f"{pat_clean}/")
        ):
            return True
    return False


_SVN_IGNORE_CACHE: dict[Path, dict[str, tuple[str, ...]] | None] = {}


def _parse_svn_propget_recursive(output: str) -> dict[str, tuple[str, ...]]:
    """Parse ``svn propget -R svn:ignore`` output into {dir_rel: (patterns, ...)}.

    svn prints a path header line (``foo :``) followed by one pattern per line;
    both indented and non-indented pattern lines are accepted. ``!``-negated
    patterns are skipped (not supported, same as the gitignore fallback).
    """
    result: dict[str, list[str]] = {}
    current: str | None = None
    for raw in output.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if not line[0].isspace() and line.endswith(":"):
            header = line[:-1].rstrip()
            current = "" if header in (".", "./") else header
            result.setdefault(current, [])
        elif current is not None:
            pat = line.strip()
            if pat and not pat.startswith("!"):
                result[current].append(pat)
    return {k: tuple(v) for k, v in result.items() if v}


def _load_svn_ignores(repo_dir: Path) -> dict[str, tuple[str, ...]] | None:
    """Read svn:ignore properties recursively (cached per repo).

    Returns None when the directory is not an SVN working copy, when the svn
    binary is unavailable, or when the command fails — callers then simply
    apply no svn-based exclusions (previous behavior).
    """
    if not (repo_dir / ".svn").exists():
        return None
    if repo_dir in _SVN_IGNORE_CACHE:
        return _SVN_IGNORE_CACHE[repo_dir]
    result: dict[str, tuple[str, ...]] | None = None
    try:
        res = subprocess.run(
            ["svn", "--non-interactive", "propget", "-R", "svn:ignore", "."],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
        if res.returncode == 0:
            result = _parse_svn_propget_recursive(res.stdout)
    except (OSError, subprocess.TimeoutExpired):
        result = None
    _SVN_IGNORE_CACHE[repo_dir] = result
    return result


def _is_svn_ignored(rel_path: str, ignores: dict[str, tuple[str, ...]] | None) -> bool:
    """Check whether rel_path (or an ancestor directory) matches an svn:ignore pattern.

    Patterns are matched against the entry name and the path relative to the
    property-owning directory, at every ancestor level (root included).
    """
    if not ignores:
        return False
    parts = rel_path.replace("\\", "/").split("/")
    for i in range(len(parts)):
        pats = ignores.get("/".join(parts[:i]))
        if not pats:
            continue
        entry = "/".join(parts[i:])
        if any(fnmatch.fnmatch(entry, pat) or fnmatch.fnmatch(parts[i], pat) for pat in pats):
            return True
    return False


def _ensure_iacorrect_gitignored(repo_dir: Path, db_path: Path) -> None:
    """Ensure .iacorrect/ is ignored in Git when storing the DB inside the repository."""
    if not (repo_dir / ".git").exists():
        return
    try:
        in_iacorrect = db_path.resolve().is_relative_to((repo_dir / ".iacorrect").resolve())
    except OSError:
        return
    if not in_iacorrect:
        return
    gi = repo_dir / ".gitignore"
    existing = gi.read_text(encoding="utf-8", errors="replace") if gi.is_file() else ""
    if any(line.strip() in (".iacorrect", ".iacorrect/") for line in existing.splitlines()):
        return
    prefix = "" if not existing or existing.endswith("\n") else "\n"
    gi.write_text(f"{existing}{prefix}.iacorrect/\n", encoding="utf-8")


_VENDOR_PATH_MARKERS = (
    "/draco/",
    "/vendor/",
    "/third_party/",
    "/third-party/",
    "/plugins/vendor/",
)
_GENERATED_JS_MARKERS = (
    "wasmBinaryFile",
    "draco_decoder",
    "var Module=",
    "var Module =",
    "/* eslint-disable */",
    "@generated",
    "DO NOT EDIT",
)


def _is_minified_js(full_path: Path, rel_path: str = "") -> bool:
    """Detect minified, vendorized, or generated JS bundles."""
    norm = rel_path.replace("\\", "/").lower()
    if any(marker in f"/{norm}" for marker in _VENDOR_PATH_MARKERS):
        return True
    if not full_path.name.lower().endswith((".js", ".mjs", ".cjs")):
        return False
    try:
        file_size = full_path.stat().st_size
        with full_path.open("rb") as fh:
            sample = fh.read(32_768).decode("utf-8", errors="replace")
    except OSError:
        return False
    if any(marker in sample[:2048] for marker in _GENERATED_JS_MARKERS):
        return True
    lines = [line for line in sample.splitlines() if line]
    if not lines:
        return False
    if any(len(line) > 1500 for line in lines):
        return True
    avg_len = sum(len(line) for line in lines) / len(lines)
    return file_size > 20_000 and avg_len > 300


def _dir_excluded(name: str, excluded_dirs: frozenset[str]) -> bool:
    """Whether a directory name is excluded (exact match, or glob for wildcard entries)."""
    if name in excluded_dirs:
        return True
    return any(
        fnmatch.fnmatch(name, pat)
        for pat in excluded_dirs
        if "*" in pat or "?" in pat or "[" in pat
    )


def _matches_exclude_pattern(rel_path: str, settings: Settings) -> bool:
    if not settings.exclude_patterns:
        return False
    norm = rel_path.replace("\\", "/")
    fname = Path(norm).name
    return any(
        fnmatch.fnmatch(norm, pat) or fnmatch.fnmatch(fname, pat)
        for pat in settings.exclude_patterns
    )


def _is_supported_file(rel_path: str, settings: Settings, check_gitignore: bool = True) -> bool:
    p = Path(rel_path)
    if any(_dir_excluded(part, settings.excluded_dirs) for part in p.parts):
        return False
    if p.name.upper() == "CACHEDIR.TAG":
        return False
    if _matches_exclude_pattern(rel_path, settings):
        return False
    name = p.name.lower()
    if any(name.endswith(ext) for ext in settings.excluded_extensions):
        return False
    if get_extractor(rel_path) is not None:
        full = settings.repo_dir / rel_path
        if (
            full.is_file()
            and full.stat().st_size <= settings.max_file_bytes
            and not _is_minified_js(full, rel_path)
        ):
            if check_gitignore and _is_git_ignored(settings.repo_dir, rel_path):
                return False
            return not _is_svn_ignored(rel_path, _load_svn_ignores(settings.repo_dir))
    return False


def _walk_repo(settings: Settings) -> list[str]:
    """Full-scan entry point: enumerate candidate files, then filter each one
    through _is_supported_file — the single source of truth for extensions,
    exclusions, ignores, size and minification checks.

    Git enumerates tracked + untracked non-ignored files itself, so per-file
    gitignore checks are skipped there; the filesystem branch relies on
    _is_supported_file for gitignore/svn:ignore filtering. Directory pruning
    during the walk is a performance optimization only (the per-file predicate
    re-checks every path component anyway).
    """
    if (settings.repo_dir / ".git").exists():
        out = subprocess.run(
            [
                "git",
                "-c",
                "core.quotePath=false",
                "-C",
                str(settings.repo_dir),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        raw_paths = [line.strip() for line in out.splitlines() if line.strip()]
        check_gitignore = False
    else:
        raw_paths = []
        svn_ignores = _load_svn_ignores(settings.repo_dir)
        for dirpath, dirnames, filenames in os.walk(str(settings.repo_dir)):
            dirnames[:] = sorted(
                d for d in dirnames if not _dir_excluded(d, settings.excluded_dirs)
            )
            rel_dir = Path(dirpath).relative_to(settings.repo_dir).as_posix()
            if svn_ignores and rel_dir != ".":
                dirnames[:] = [
                    d for d in dirnames if not _is_svn_ignored(f"{rel_dir}/{d}", svn_ignores)
                ]
            raw_paths.extend(
                (Path(dirpath) / fname).relative_to(settings.repo_dir).as_posix()
                for fname in filenames
            )
        check_gitignore = True
    files = sorted(
        rel
        for rel in set(raw_paths)
        if _is_supported_file(rel, settings, check_gitignore=check_gitignore)
    )
    return files


def _build_symbol_embed_text(ext: FileExtraction, sym: ExtractedSymbol) -> str:
    """Compact header so Javadoc and code body fit cleanly inside embedding window."""
    file_name = Path(ext.path).name
    qual = f"{sym.parent_name}.{sym.name}".strip(".")
    parts = [f"{file_name} | {qual} ({sym.symbol_type})"]
    if sym.signature:
        parts.append(sym.signature[:260])
    if sym.doc:
        parts.append(f"Doc: {sym.doc[:400]}")
    if sym.body_preview:
        parts.append(sym.body_preview[:1400])
    return "\n".join(parts)


def _build_summary_embed_text(
    file_path: str,
    package_name: str,
    summary: str,
    symbol_names: list[str],
) -> str:
    return (
        f"{Path(file_path).name} ({package_name})\n"
        f"{summary}\n"
        f"Symbols: {', '.join(symbol_names[:25])}"
    )


def _delete_file_data(
    conn: sqlite3.Connection, file_path: str, purge_cochanges: bool = False
) -> None:
    sym_ids = [
        r["id"] for r in conn.execute("SELECT id FROM symbols WHERE file_path = ?", (file_path,))
    ]
    if sym_ids:
        placeholders = ",".join("?" for _ in sym_ids)
        conn.execute(f"DELETE FROM fts_symbols WHERE symbol_id IN ({placeholders})", sym_ids)
    conn.execute("DELETE FROM symbols WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM file_imports WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM type_relations WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM ui_strings WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM fts_ui WHERE file_path = ?", (file_path,))
    conn.execute("DELETE FROM fts_files WHERE file_path = ?", (file_path,))

    for tbl, itype in (("vec_symbols", "symbol"), ("vec_summaries", "file_summary")):
        vec_ids = [
            r["item_id"]
            for r in conn.execute(
                "SELECT item_id FROM vec_item_map WHERE file_path = ? AND item_type = ?",
                (file_path, itype),
            )
        ]
        if vec_ids:
            ph = ",".join("?" for _ in vec_ids)
            conn.execute(f"DELETE FROM {tbl} WHERE item_id IN ({ph})", vec_ids)
            conn.execute(f"DELETE FROM vec_item_map WHERE item_id IN ({ph})", vec_ids)

    if purge_cochanges:
        conn.execute(
            "DELETE FROM co_changes WHERE file_a = ? OR file_b = ?",
            (file_path, file_path),
        )

    # Commit history rows are kept (immutable), but file references to the
    # deleted path must go so the intent channel never surfaces dead files.
    conn.execute("DELETE FROM commit_files WHERE file_path = ?", (file_path,))


def _apply_co_changes(
    conn: sqlite3.Connection,
    commits_files: list[list[str]],
    max_files: int,
) -> int:
    tracked_files = {r["path"] for r in conn.execute("SELECT path FROM files")}
    pairs_updated = 0
    for files in commits_files:
        unique_files = sorted({f for f in files if f in tracked_files})
        if len(unique_files) < 2 or len(unique_files) > max_files:
            continue
        for a, b in itertools.combinations(unique_files, 2):
            conn.execute(
                """
                INSERT INTO co_changes(file_a, file_b, weight)
                VALUES (?, ?, 1)
                ON CONFLICT(file_a, file_b) DO UPDATE SET weight = weight + 1
                """,
                (a, b),
            )
            pairs_updated += 1
    return pairs_updated


#: Mechanical commit messages carry no change intent (release automation).
_MECHANICAL_COMMIT_RE = re.compile(
    r"^\[maven-release-plugin\]|prepare for next development iteration|prepare release|^Bump |^Version "
)

#: Opt-in LLM drafting of commit messages: bounded material per commit so a
#: single generation stays cheap (few files, truncated context each).
_COMMIT_MSG_MAX_FILES = 8
_COMMIT_MSG_MAX_CONTEXT_CHARS = 400
_COMMIT_MSG_SYSTEM_PROMPT = (
    "You write Git commit messages for a code index. You are given the indexed "
    "context (business summary or code skeleton) of the files a commit touched. "
    "Reply with ONE commit subject line only: at most 72 characters, no quotes, "
    "no trailing period, describing what changed. Write in the language of the "
    "provided context. Reply with nothing else."
)


def _sanitize_commit_message(message: str) -> str:
    """Single-line, bounded, non-mechanical commit message (or '' to discard)."""
    text = " ".join(message.split()).strip().strip("\"'`").rstrip(".").strip("\"'`")
    if not text or len(text) > 160 or _MECHANICAL_COMMIT_RE.search(text):
        return ""
    return text


def _commit_message_material(
    conn: sqlite3.Connection, files: tuple[str, ...]
) -> list[tuple[str, str]]:
    """(path, context) pairs for the files a commit touched.

    Context = the file summary when available, the class skeleton otherwise —
    both are indexed material, never the raw diff. Files absent from the index
    are skipped; if nothing remains, the commit gets no draft (no fabrication).
    """
    materials: list[tuple[str, str]] = []
    for fp in files[:_COMMIT_MSG_MAX_FILES]:
        row = conn.execute(
            "SELECT summary, class_skeleton FROM files WHERE path = ?", (fp,)
        ).fetchone()
        if row is None:
            continue
        text = (row["summary"] or "").strip() or (row["class_skeleton"] or "").strip()
        if text:
            materials.append((fp, text[:_COMMIT_MSG_MAX_CONTEXT_CHARS]))
    return materials


def _generate_missing_commit_messages(
    conn: sqlite3.Connection,
    empty_records: list[CommitRecord],
    known: set[str],
    llm: LLMClientProtocol | None,
    settings: Settings,
    memory_guard: MemoryGuard | None,
    max_generated: int,
) -> int:
    """Draft messages for commits whose VCS message is empty (opt-in, v6).

    Only runs when there is something to ground the draft on: the indexed
    context of the files the commit touched (summary, else skeleton). Commits
    with no indexed material are skipped, hashes already stored (a previous
    run may have drafted them) are never regenerated, and drafts are stored
    with ``source = 'llm'`` so human and synthetic intent stay distinguishable.
    """
    own_llm: LLMClient | None = None
    if llm is None:
        own_llm = LLMClient(settings.summary_llm_base_url, settings.summary_llm_model)
        active_llm: LLMClientProtocol = own_llm
    else:
        active_llm = llm
    try:
        generated = 0
        for rec in empty_records:
            if max_generated > 0 and generated >= max_generated:
                break
            if rec.hash in known:
                continue
            materials = _commit_message_material(conn, rec.files)
            if not materials:
                continue
            if memory_guard is not None:
                memory_guard.check_now("commit message generation")
            listing = "\n".join(f"- {fp}: {text}" for fp, text in materials)
            try:
                message = active_llm.chat(
                    system=_COMMIT_MSG_SYSTEM_PROMPT,
                    user=(
                        "A commit touched these files (indexed context):\n\n"
                        f"{listing}\n\nWrite the commit subject line for this commit."
                    ),
                    max_tokens=64,
                    temperature=0.1,
                    disable_thinking=True,
                )
            except Exception as exc:  # resilience: one LLM error does not kill the sync
                first_line = str(exc).splitlines()[0][:120] if str(exc) else "-"
                logger.warning(
                    "Commit message draft failed for %s (%s: %s)",
                    rec.hash[:12],
                    type(exc).__name__,
                    first_line,
                )
                continue
            message = _sanitize_commit_message(message)
            if not message:
                continue
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO commits(hash, message, committed_at, source) "
                    "VALUES (?, ?, ?, 'llm')",
                    (rec.hash, message, rec.committed_at),
                )
                for fp in rec.files:
                    conn.execute(
                        "INSERT OR IGNORE INTO commit_files(commit_hash, file_path) "
                        "VALUES (?, ?)",
                        (rec.hash, fp),
                    )
            known.add(rec.hash)
            generated += 1
            logger.info("Drafted commit message for %s: %s", rec.hash[:12], message)
        return generated
    finally:
        if own_llm is not None and hasattr(own_llm, "close"):
            own_llm.close()


def _sync_commit_messages(
    conn: sqlite3.Connection,
    vcs: VcsBackend,
    embedder: EmbedderProtocol,
    last_rev: str | None,
    head_rev: str,
    full: bool,
    generate_missing: bool = False,
    max_generated: int = 0,
    llm: LLMClientProtocol | None = None,
    settings: Settings | None = None,
    memory_guard: MemoryGuard | None = None,
) -> tuple[int, int, int]:
    """Upsert the commit history (messages = change intent) and embed new ones.

    Commits are immutable history: a hash already stored never changes its
    message, so sync is append-only and embedding is skipped for commits
    already mapped in ``vec_item_map`` (``item_type = 'commit'``). Mechanical
    messages (release automation) and empty messages are excluded — they add
    noise to the intent space without semantic value. Empty messages are only
    re-visited when ``generate_missing`` is on (opt-in LLM drafting, v6).
    Returns ``(commits_stored, vectors_embedded, messages_generated)``.
    """
    if generate_missing:
        # Full walk: also retries commits left empty by previous runs. Cheap
        # (git log only) and idempotent: hash-keyed upserts + known-set skip.
        records = vcs.commit_log(None, head_rev)
    elif not full and last_rev is not None and last_rev == head_rev:
        # Rien de neuf côté VCS. On saute uniquement si l'espace intent est
        # déjà peuplé et entièrement vectorisé. Une base antérieure au canal
        # commit (migration v4 -> v5) a la table commits vide : il faut alors
        # parcourir tout l'historique (l'upsert est idempotent par hash).
        n_commits = conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0]
        n_vecs = conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'commit'"
        ).fetchone()[0]
        if n_commits and n_commits == n_vecs:
            return 0, 0, 0
        records = vcs.commit_log(None, head_rev)
    else:
        records = vcs.commit_log(None if full else last_rev, head_rev)

    known = {r["hash"] for r in conn.execute("SELECT hash FROM commits")}
    stored = 0
    empty_records: list[CommitRecord] = []
    with conn:
        for rec in records:
            msg = rec.message.strip()
            if not msg:
                empty_records.append(rec)
                continue
            if _MECHANICAL_COMMIT_RE.search(msg):
                continue
            conn.execute(
                "INSERT OR IGNORE INTO commits(hash, message, committed_at) VALUES (?, ?, ?)",
                (rec.hash, msg, rec.committed_at),
            )
            for fp in rec.files:
                conn.execute(
                    "INSERT OR IGNORE INTO commit_files(commit_hash, file_path) VALUES (?, ?)",
                    (rec.hash, fp),
                )
            if rec.hash not in known:
                known.add(rec.hash)
                stored += 1

    generated = 0
    if generate_missing and empty_records and settings is not None:
        generated = _generate_missing_commit_messages(
            conn,
            empty_records,
            known,
            llm,
            settings,
            memory_guard,
            max_generated,
        )

    pending = conn.execute(
        """
        SELECT c.hash, c.message
        FROM commits c
        LEFT JOIN vec_item_map m ON m.ref_id = c.hash AND m.item_type = 'commit'
        WHERE m.item_id IS NULL
        ORDER BY c.hash
        """
    ).fetchall()

    embedded = 0
    with conn:
        for i in range(0, len(pending), 64):
            chunk = pending[i : i + 64]
            vectors = embedder.embed_passages([r["message"] for r in chunk])
            for r, vec in zip(chunk, vectors, strict=True):
                item_id = conn.execute(
                    "INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash) "
                    "VALUES ('', 'commit', ?, ?)",
                    (r["hash"], r["hash"]),
                ).lastrowid
                conn.execute(
                    "INSERT INTO vec_commits(item_id, embedding, ref_id) VALUES (?, ?, ?)",
                    (item_id, pack_vector(vec), r["hash"]),
                )
                embedded += 1
    return stored, embedded, generated


def index_repository(
    settings: Settings,
    full: bool = False,
    force_reembed: bool = False,
    summarize: bool = False,
    max_summaries: int = 60,
    generate_commit_messages: bool = False,
    max_generated_commit_messages: int = 100,
    embedder: EmbedderProtocol | None = None,
    llm: LLMClientProtocol | None = None,
    memory_guard: MemoryGuard | None = None,
) -> dict:
    """Index or incrementally update the repository in SQLite.

    Thin orchestrator: each phase lives in its own testable function —
    _open_index_db (consistency guards / rebuild), _compute_change_set (VCS
    diff), _purge_deleted_and_stale, _index_candidate_batches (extract /
    embed / write) and _finalize_index (co-change + metadata).

    P0-3: a full rebuild runs against a temporary database that is swapped in
    atomically (``os.replace``) once every phase succeeded. The existing index
    therefore survives any crash, interruption or error mid-rebuild.
    """
    vcs = detect_vcs(settings.repo_dir, expected=settings.expected_vcs)
    head_rev = vcs.head_revision()
    if memory_guard is not None:
        memory_guard.check_now("index start")

    active_embedder: EmbedderProtocol = embedder if embedder is not None else make_embedder(
        settings.embedding_model, settings.cache_dir, settings.embedding_url
    )
    emb_dim = active_embedder.dim

    pipeline_args: dict[str, Any] = dict(
        vcs=vcs,
        head_rev=head_rev,
        emb_dim=emb_dim,
        full=full,
        force_reembed=force_reembed,
        active_embedder=active_embedder,
        summarize=summarize,
        max_summaries=max_summaries,
        generate_commit_messages=generate_commit_messages,
        max_generated_commit_messages=max_generated_commit_messages,
        llm=llm,
        memory_guard=memory_guard,
    )

    # P0-3 : préflight en lecture seule — un rebuild complet part sur une base
    # temporaire échangée atomiquement ; l'incrémental écrit en place.
    if _preflight_full_rebuild(settings, vcs, head_rev, emb_dim, full, force_reembed):
        return _index_with_atomic_swap(settings, pipeline_args)

    return _run_index_pipeline(settings, **pipeline_args)


def _index_with_atomic_swap(settings: Settings, pipeline_args: dict) -> dict:
    """Run a full rebuild on a temporary DB, then swap it in atomically (P0-3).

    Any failure (extraction, embedding, interruption) leaves the original
    index untouched: the temporary database is discarded and the exception is
    propagated. On success the swap replaces the old file in one step.
    """
    _cleanup_stale_rebuilds(settings.db_path)
    tmp_path = _rebuild_tmp_path(settings.db_path)
    tmp_settings = replace(settings, db_path=tmp_path)
    try:
        result = _run_index_pipeline(tmp_settings, **pipeline_args)
    except BaseException:
        _discard_rebuild(tmp_path)
        raise
    _swap_rebuilt_db(tmp_path, settings.db_path)
    return result


def _run_index_pipeline(
    settings: Settings,
    *,
    vcs: VcsBackend,
    head_rev: str,
    emb_dim: int,
    full: bool,
    force_reembed: bool,
    active_embedder: EmbedderProtocol,
    summarize: bool,
    max_summaries: int,
    generate_commit_messages: bool,
    max_generated_commit_messages: int,
    llm: LLMClientProtocol | None,
    memory_guard: MemoryGuard | None,
) -> dict:
    """Run every indexing phase against ``settings.db_path`` and return stats."""
    conn, last_rev, prev_dirty, full = _open_index_db(
        settings, vcs, head_rev, full, emb_dim, force_reembed
    )

    candidate_paths, deleted_paths, current_dirty = _compute_change_set(
        conn, settings, vcs, last_rev, head_rev, prev_dirty
    )

    actually_deleted = _purge_deleted_and_stale(conn, settings, deleted_paths)

    batch = _index_candidate_batches(
        conn, settings, active_embedder, sorted(candidate_paths), full, memory_guard
    )

    co_pairs = _finalize_index(
        conn,
        settings,
        vcs,
        head_rev,
        last_rev,
        prev_dirty,
        current_dirty,
        emb_dim,
        had_changes=bool(deleted_paths) or batch.upserted_files > 0,
    )

    commits_stored, commit_vectors, commit_messages_generated = _sync_commit_messages(
        conn,
        vcs,
        active_embedder,
        last_rev,
        head_rev,
        full,
        generate_missing=generate_commit_messages,
        max_generated=max_generated_commit_messages,
        llm=llm,
        settings=settings,
        memory_guard=memory_guard,
    )

    summaries_generated = 0
    summaries_remaining = 0
    if summarize:
        summaries_generated, summaries_remaining = _generate_class_summaries(
            conn,
            settings,
            active_embedder,
            max_summaries=max_summaries,
            llm=llm,
            memory_guard=memory_guard,
        )

    stats = get_stats(conn)
    conn.close()
    return {
        "head_commit": head_rev,
        "upserted_files": batch.upserted_files,
        "deleted_files": actually_deleted,
        "embedded_symbols": batch.embedded_symbols,
        "reused_symbols": batch.reused_symbols,
        "cochange_pairs_updated": co_pairs,
        "commits_stored": commits_stored,
        "commit_vectors_embedded": commit_vectors,
        "commit_messages_generated": commit_messages_generated,
        "summaries_generated": summaries_generated,
        "summaries_eligible_remaining": summaries_remaining,
        "stats": stats,
    }


def _open_index_db(
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    full: bool,
    emb_dim: int,
    force_reembed: bool = False,
) -> tuple[sqlite3.Connection, str | None, set[str], bool]:
    """Open the index DB, applying every consistency guard that forces a rebuild.

    Guards: unreadable meta -> rebuild; embedding model/dim change -> fail-fast
    unless ``force_reembed`` (explicit ``--force-reembed``) authorises the
    rebuild; repository identity change (``svn switch``, repo swap) -> rebuild;
    non-linear history or rollback -> rebuild.
    Returns (conn, last_rev, prev_dirty, full).
    """
    meta: dict[str, str] = {}
    # Guard against missing/corrupt meta or embedding model/dim mismatch
    if not full and settings.db_path.exists():
        try:
            tmp_conn = connect(settings.db_path)
            meta = {r["key"]: r["value"] for r in tmp_conn.execute("SELECT key, value FROM meta")}
            tmp_conn.close()
        except sqlite3.Error:
            meta = {}
            full = True
        prev_model = meta.get("embedding_model")
        prev_dim = meta.get("embedding_dim")
        current_model = effective_embedding_model(settings)
        if (prev_model and prev_model != current_model) or (
            prev_dim and int(prev_dim) != emb_dim
        ):
            if not force_reembed:
                # P0-2 : ne jamais détruire l'index silencieusement. Le rebuild
                # n'a lieu que sur opt-in explicite (--force-reembed).
                raise EmbeddingModelMismatchError(
                    prev_model or "?",
                    prev_dim or "?",
                    current_model,
                    emb_dim,
                )
            logger.warning(
                "Embedding model changed (%s/%s -> %s/%s); --force-reembed given, full rebuild.",
                prev_model,
                prev_dim,
                current_model,
                emb_dim,
            )
            full = True

        # Checkout identity guard: `svn switch` (or a repo swap) changes the
        # identity without necessarily changing the revision number.
        identity = vcs.repository_identity()
        prev_identity = meta.get("repo_identity")
        if prev_identity and prev_identity != identity:
            logger.info(
                "Repository identity changed (%s -> %s); forcing full rebuild.",
                prev_identity,
                identity,
            )
            full = True

    if full:
        # In-place reset (DROP tables) rather than file deletion: on Windows a
        # concurrent reader would otherwise trip WinError 32 on the unlink.
        reset_index_db(settings.db_path)

    _ensure_iacorrect_gitignored(settings.repo_dir, settings.db_path)
    conn = connect(settings.db_path)
    init_schema(conn, emb_dim)

    row = conn.execute("SELECT value FROM meta WHERE key = 'last_indexed_commit'").fetchone()
    last_rev = None if full else (row["value"] if row else None)

    dirty_row = conn.execute("SELECT value FROM meta WHERE key = 'last_dirty_paths'").fetchone()
    prev_dirty: set[str] = (
        set(json.loads(dirty_row["value"])) if dirty_row and dirty_row["value"] else set()
    )

    needs_rebuild = (
        last_rev is not None and last_rev != head_rev and vcs.needs_full_rebuild(last_rev, head_rev)
    )

    if needs_rebuild:
        logger.info(
            "Non-linear history or rollback (%s -> %s); rebuilding index.", last_rev, head_rev
        )
        conn.close()
        reset_index_db(settings.db_path)
        conn = connect(settings.db_path)
        init_schema(conn, emb_dim)
        last_rev = None
        prev_dirty.clear()

    return conn, last_rev, prev_dirty, full


def _compute_change_set(
    conn: sqlite3.Connection,
    settings: Settings,
    vcs: VcsBackend,
    last_rev: str | None,
    head_rev: str,
    prev_dirty: set[str],
) -> tuple[set[str], set[str], set[str]]:
    """Compute upsert candidates, deletions and dirty paths for this run.

    Three modes: full scan (no previous revision), filesystem incremental
    (no VCS), and VCS-driven incremental (diff since last revision + uncommitted
    changes + re-verification of previously dirty paths).
    """

    deleted_paths: set[str] = set()
    candidate_paths: set[str] = set()
    current_dirty: set[str] = set()

    if last_rev is None:
        candidate_paths.update(_walk_repo(settings))
        logger.info("Full scan: %d supported files found.", len(candidate_paths))
    elif head_rev == "no-vcs" and last_rev == "no-vcs":
        disk_paths = set(_walk_repo(settings))
        db_paths = {r["path"] for r in conn.execute("SELECT path FROM files")}
        deleted_paths = db_paths - disk_paths
        candidate_paths = disk_paths
        logger.info(
            "Filesystem incremental scan: %d files on disk, %d deleted.",
            len(candidate_paths),
            len(deleted_paths),
        )
    else:
        if last_rev != head_rev:
            diff = vcs.diff_since(last_rev, head_rev)
            deleted_paths.update(diff.deleted_paths)
            for ddir in diff.deleted_dirs:
                for fr in conn.execute("SELECT path FROM files WHERE path LIKE ?", (f"{ddir}/%",)):
                    deleted_paths.add(fr["path"])
            for p in diff.upsert_paths:
                if _is_supported_file(p, settings):
                    candidate_paths.add(p)
                else:
                    deleted_paths.add(p)

        wt = vcs.uncommitted_changes()
        deleted_paths.update(wt.deleted_paths)
        for p in wt.upsert_paths:
            if _is_supported_file(p, settings):
                candidate_paths.add(p)
                current_dirty.add(p)
            else:
                deleted_paths.add(p)

        # Re-verify previously dirty paths in case they were reverted or deleted
        for old_dp in prev_dirty:
            full_p = settings.repo_dir / old_dp
            if not full_p.is_file() or not _is_supported_file(old_dp, settings):
                deleted_paths.add(old_dp)
            else:
                candidate_paths.add(old_dp)

        # Extractor version bump: re-extract IN PLACE every file whose stored
        # output version differs from the version expected for its language
        # (per-language OUTPUT_VERSIONS, floored at EXTRACTOR_VERSION). The
        # per-file check in the batch loop then refuses to skip them, while
        # unchanged summaries and symbol vectors survive — no wasteful LLM
        # re-summarization or re-embedding, and no table drop (co-change history
        # and meta are preserved). Bumping one language's version therefore only
        # re-extracts that language's files.
        stale_rows = [
            row
            for row in conn.execute("SELECT path, language, extractor_version FROM files")
            if row["extractor_version"] is None
            or row["extractor_version"] != expected_version_for(row["language"])
        ]
        if stale_rows:
            candidate_paths.update(row["path"] for row in stale_rows)
            logger.info(
                "Extractor version changed: %d file(s) will be re-extracted in place.",
                len(stale_rows),
            )

        deleted_paths -= candidate_paths
        if not candidate_paths and not deleted_paths and last_rev == head_rev:
            logger.info("Index already up to date at %s.", head_rev[:10])
        else:
            logger.info(
                "Incremental update (%s -> %s): %d upsert candidates, %d deleted",
                last_rev[:10],
                head_rev[:10],
                len(candidate_paths),
                len(deleted_paths),
            )

    return candidate_paths, deleted_paths, current_dirty


def _purge_deleted_and_stale(
    conn: sqlite3.Connection, settings: Settings, deleted_paths: set[str]
) -> int:
    """Delete indexed data for removed files, then prune stale DB rows.

    Stale rows are files that are no longer supported (e.g. exclusion config
    changes such as bin/) or no longer exist on disk. Git-ignored paths never
    surface as deletion candidates, so stale rows would otherwise linger forever
    and pollute search results.
    """
    actually_deleted = 0
    if deleted_paths:
        with conn:
            for dpath in sorted(deleted_paths):
                exists_row = conn.execute("SELECT 1 FROM files WHERE path = ?", (dpath,)).fetchone()
                if exists_row is not None:
                    _delete_file_data(conn, dpath, purge_cochanges=True)
                    conn.execute("DELETE FROM files WHERE path = ?", (dpath,))
                    actually_deleted += 1

    stale_paths = []
    for row in conn.execute("SELECT path FROM files"):
        spath = row["path"]
        # Support check first (pure CPU, no I/O): unsupported rows (e.g. bin/
        # after an exclusion change) skip the filesystem stat entirely.
        if (
            not _is_supported_file(spath, settings, check_gitignore=False)
            or not (settings.repo_dir / spath).is_file()
        ):
            stale_paths.append(spath)
    if stale_paths:
        with conn:
            for spath in stale_paths:
                _delete_file_data(conn, spath, purge_cochanges=True)
                conn.execute("DELETE FROM files WHERE path = ?", (spath,))
        actually_deleted += len(stale_paths)
        logger.info("Pruned %d stale DB entries (unsupported or deleted).", len(stale_paths))

    return actually_deleted


@dataclass
class _BatchStats:
    """Aggregated counters of the extract/embed/write phase."""

    upserted_files: int = 0
    embedded_symbols: int = 0
    reused_symbols: int = 0


def _index_candidate_batches(
    conn: sqlite3.Connection,
    settings: Settings,
    active_embedder: EmbedderProtocol,
    sorted_candidates: list[str],
    full: bool,
    memory_guard: MemoryGuard | None,
) -> _BatchStats:
    """Stream extraction, embedding, and SQLite writes in bounded file batches."""
    batch_files = max(1, settings.index_batch_files)
    embed_bs = max(1, settings.embed_batch_size)
    total_upserted = 0
    total_embedded = 0
    total_reused = 0
    total_batches = (len(sorted_candidates) + batch_files - 1) // batch_files
    index_start = datetime.now(UTC)
    files_done = 0
    # Log at most ~20 times over a full run (plus on the last batch)
    log_every_batches = max(1, total_batches // 20)
    t_extract_s = 0.0
    t_embed_s = 0.0
    t_write_s = 0.0
    now_iso = datetime.now(UTC).isoformat()

    for batch_no, start_idx in enumerate(range(0, len(sorted_candidates), batch_files), 1):
        if memory_guard is not None:
            memory_guard.check_now("index batch extract")

        batch_paths = sorted_candidates[start_idx : start_idx + batch_files]
        extractions: list[FileExtraction] = []
        cached_vecs_by_file: dict[str, dict[str, bytes]] = {}
        # summaries + vecteurs des fichiers ré-extrayés avec un contenu inchangé
        # (bump d'EXTRACTOR_VERSION) : préservés pour éviter une régénération LLM
        # inutile sur un contenu strictement identique.
        preserved_meta: dict[str, tuple[str, bytes | None]] = {}

        t0 = time.perf_counter()
        for rel_path in batch_paths:
            ext = extract_file(settings.repo_dir, rel_path)
            if ext is None:
                continue
            existing = conn.execute(
                "SELECT content_hash, extractor_version, language, summary FROM files WHERE path = ?",
                (rel_path,),
            ).fetchone()
            if (
                existing
                and existing["content_hash"] == ext.content_hash
                and existing["extractor_version"] == expected_version_for(existing["language"])
                and not full
            ):
                continue

            if existing and existing["content_hash"] == ext.content_hash and existing["summary"]:
                sv = conn.execute(
                    """
                    SELECT v.embedding
                    FROM vec_item_map m
                    JOIN vec_summaries v ON v.item_id = m.item_id
                    WHERE m.file_path = ? AND m.item_type = 'file_summary'
                    """,
                    (rel_path,),
                ).fetchone()
                preserved_meta[rel_path] = (
                    existing["summary"],
                    sv["embedding"] if sv else None,
                )

            cached: dict[str, bytes] = {}
            for vr in conn.execute(
                """
                SELECT m.content_hash, v.embedding
                FROM vec_item_map m
                JOIN vec_symbols v ON v.item_id = m.item_id
                WHERE m.file_path = ? AND m.item_type = 'symbol'
                """,
                (rel_path,),
            ):
                cached[vr["content_hash"]] = vr["embedding"]
            cached_vecs_by_file[rel_path] = cached
            extractions.append(ext)
        t_extract_s += time.perf_counter() - t0

        if not extractions:
            continue

        texts_to_embed: list[str] = []
        embed_targets: list[tuple[int, int]] = []
        batch_reused = 0

        for ext_idx, ext in enumerate(extractions):
            cached = cached_vecs_by_file.get(ext.path, {})
            for sym_idx, sym in enumerate(ext.symbols):
                if sym.content_hash in cached:
                    batch_reused += 1
                else:
                    texts_to_embed.append(_build_symbol_embed_text(ext, sym))
                    embed_targets.append((ext_idx, sym_idx))

        computed_vecs: dict[tuple[int, int], bytes] = {}
        if texts_to_embed:
            logger.info(
                "Computing %d symbol embeddings (reused %d)...",
                len(texts_to_embed),
                batch_reused,
            )
            t0 = time.perf_counter()
            vectors = active_embedder.embed_passages(texts_to_embed, batch_size=embed_bs)
            t_embed_now = time.perf_counter() - t0
            t_embed_s += t_embed_now
            logger.info(
                "Embedded %d symbols (batch %d/%d files, %.1f%%) | total embedded=%d reused=%d | %.1f sym/s | elapsed=%.1fs",
                len(texts_to_embed),
                batch_no,
                total_batches,
                100.0 * batch_no / total_batches if total_batches else 100.0,
                total_embedded + len(texts_to_embed),
                total_reused + batch_reused,
                len(texts_to_embed) / t_embed_now if t_embed_now > 0 else 0.0,
                (datetime.now(UTC) - index_start).total_seconds(),
            )
            for target, vec in zip(embed_targets, vectors, strict=True):
                computed_vecs[target] = pack_vector(vec)

        if memory_guard is not None:
            memory_guard.check_now("index batch write")

        t0 = time.perf_counter()
        with conn:
            for ext_idx, ext in enumerate(extractions):
                _delete_file_data(conn, ext.path, purge_cochanges=False)
                conn.execute(
                    """
                    INSERT INTO files(
                        path, content_hash, extractor_version, language, file_role,
                        package_name, class_skeleton, summary, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        content_hash = excluded.content_hash,
                        extractor_version = excluded.extractor_version,
                        language = excluded.language,
                        file_role = excluded.file_role,
                        package_name = excluded.package_name,
                        class_skeleton = excluded.class_skeleton,
                        summary = excluded.summary,
                        updated_at = excluded.updated_at
                    """,
                    (
                        ext.path,
                        ext.content_hash,
                        expected_version_for(ext.language),
                        ext.language,
                        ext.file_role,
                        ext.package_name,
                        ext.class_skeleton,
                        preserved_meta.get(ext.path, (None, None))[0],
                        now_iso,
                    ),
                )
                preserved = preserved_meta.get(ext.path)
                conn.execute(
                    """
                    INSERT INTO fts_files(file_path, package_name, summary, skeleton)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        ext.path,
                        ext.package_name,
                        preserved[0] if preserved else "",
                        ext.class_skeleton,
                    ),
                )
                if preserved is not None and preserved[1] is not None:
                    # Re-colle le vecteur de summary préservé (détruit par
                    # _delete_file_data) : même contenu → même résumé valide.
                    mcur = conn.execute(
                        """
                        INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash)
                        VALUES (?, 'file_summary', ?, ?)
                        """,
                        (ext.path, ext.path, f"summary:{len(preserved[0])}"),
                    )
                    conn.execute(
                        """
                        INSERT INTO vec_summaries(item_id, embedding, ref_id, file_path)
                        VALUES (?, ?, ?, ?)
                        """,
                        (mcur.lastrowid, preserved[1], ext.path, ext.path),
                    )

                for imp in ext.imports:
                    conn.execute(
                        "INSERT OR IGNORE INTO file_imports(file_path, imported_symbol) VALUES (?, ?)",
                        (ext.path, imp),
                    )

                for rel in ext.relations:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO type_relations(
                            file_path, source_class, relation, target_type,
                            target_fqn, source_method, line_start
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ext.path,
                            rel.source_class,
                            rel.relation,
                            rel.target_type,
                            rel.target_fqn or None,
                            rel.source_method,
                            rel.line_start,
                        ),
                    )

                for ui in ext.ui_strings:
                    conn.execute(
                        """
                        INSERT INTO ui_strings(file_path, line, kind, key, text)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (ext.path, ui.line, ui.kind, ui.key, ui.text),
                    )
                    conn.execute(
                        "INSERT INTO fts_ui(file_path, kind, key, text) VALUES (?, ?, ?, ?)",
                        (ext.path, ui.kind, ui.key, ui.text),
                    )

                cached = cached_vecs_by_file.get(ext.path, {})
                for sym_idx, sym in enumerate(ext.symbols):
                    cur = conn.execute(
                        """
                        INSERT INTO symbols(
                            file_path, parent_name, name, symbol_type,
                            signature, doc, body_preview, start_line, end_line, content_hash
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ext.path,
                            sym.parent_name,
                            sym.name,
                            sym.symbol_type,
                            sym.signature,
                            sym.doc,
                            sym.body_preview,
                            sym.start_line,
                            sym.end_line,
                            sym.content_hash,
                        ),
                    )
                    sym_id = cur.lastrowid
                    tokens = split_identifier_tokens(
                        f"{ext.path} {sym.parent_name} {sym.name} {sym.signature}"
                    )
                    conn.execute(
                        """
                        INSERT INTO fts_symbols(
                            symbol_id, file_path, parent_name, name, signature, doc, body_preview, tokens
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sym_id,
                            ext.path,
                            sym.parent_name,
                            sym.name,
                            sym.signature,
                            sym.doc,
                            sym.body_preview,
                            tokens,
                        ),
                    )

                    vec_blob = cached.get(sym.content_hash) or computed_vecs.get((ext_idx, sym_idx))
                    if vec_blob is not None:
                        mcur = conn.execute(
                            """
                            INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash)
                            VALUES (?, 'symbol', ?, ?)
                            """,
                            (ext.path, str(sym_id), sym.content_hash),
                        )
                        item_id = mcur.lastrowid
                        conn.execute(
                            """
                            INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path)
                            VALUES (?, ?, ?, ?)
                            """,
                            (item_id, vec_blob, str(sym_id), ext.path),
                        )

        t_write_s += time.perf_counter() - t0

        total_upserted += len(extractions)
        total_embedded += len(texts_to_embed)
        total_reused += batch_reused
        files_done += len(batch_paths)

        # Log at most ~20 times per run (plus the last batch) to avoid noise
        if batch_no % log_every_batches == 0 or batch_no == total_batches:
            elapsed = (datetime.now(UTC) - index_start).total_seconds()
            pct = 100.0 * batch_no / total_batches if total_batches else 100.0
            rate = files_done / elapsed if elapsed > 0 else 0.0
            logger.info(
                "Progress: %d/%d files (%.1f%%) | embedded=%d reused=%d | %.1f files/s | "
                "extract=%.1fs embed=%.1fs write=%.1fs | elapsed=%.1fs | last=%s",
                files_done,
                len(sorted_candidates),
                pct,
                total_embedded,
                total_reused,
                rate,
                t_extract_s,
                t_embed_s,
                t_write_s,
                elapsed,
                batch_paths[-1],
            )

    return _BatchStats(
        upserted_files=total_upserted,
        embedded_symbols=total_embedded,
        reused_symbols=total_reused,
    )


def _finalize_index(
    conn: sqlite3.Connection,
    settings: Settings,
    vcs: VcsBackend,
    head_rev: str,
    last_rev: str | None,
    prev_dirty: set[str],
    current_dirty: set[str],
    emb_dim: int,
    had_changes: bool,
) -> int:
    """Apply co-change pairs (if the revision moved) and persist run metadata."""
    cochange_commits: list[list[str]] = []
    if last_rev != head_rev:
        cochange_commits = vcs.cochange_commits(
            last_rev, head_rev, max_files=settings.max_cochange_files
        )

    co_pairs = 0
    if had_changes or last_rev != head_rev or current_dirty != prev_dirty:
        with conn:
            if cochange_commits:
                co_pairs = _apply_co_changes(conn, cochange_commits, settings.max_cochange_files)

            for k, v in (
                ("last_indexed_commit", head_rev),
                # Identity of the indexed repository: lets read commands warn when the
                # index is queried for a different repo (silent wrong-index trap).
                ("repo_root", str(settings.repo_dir.resolve())),
                # Checkout identity (repo URL, or svn root + branch path): detects
                # svn switch and repo swaps that revision numbers alone cannot.
                ("repo_identity", vcs.repository_identity()),
                ("embedding_model", effective_embedding_model(settings)),
                ("embedding_dim", str(emb_dim)),
                ("last_dirty_paths", json.dumps(sorted(current_dirty))),
            ):
                conn.execute(
                    """
                    INSERT INTO meta(key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (k, v),
                )
    return co_pairs


_CODE_SUMMARY_SYSTEM_PROMPT = (
    "You are a software architect. Summarize the business and technical role of this file "
    "in 2 to 3 concise sentences in English, preserving exact key technical terms, class names, "
    "and protocol/API concepts. Base your summary strictly on the provided imports, signatures, "
    "and code snippets; never guess the domain from the project or file name if not shown. "
    "No bullet points, no markdown."
)

_DOC_SUMMARY_SYSTEM_PROMPT = (
    "You are a technical writer. Summarize in 2 to 3 concise sentences in English what this "
    "documentation file explains (topics covered, workflows, configuration options), preserving "
    "exact key terms, file names, and option names. Base your summary strictly on the provided "
    "content; never invent features or steps that are not shown. No bullet points, no markdown."
)


def _select_unsummarized_rows(conn: sqlite3.Connection, role: str) -> list[sqlite3.Row]:
    """Unsummarized files of one role that have symbols, most informative first."""
    if role == "code":
        order = "sym_count DESC, f.path ASC"
    else:
        order = "LENGTH(f.class_skeleton) DESC, f.path ASC"
    return conn.execute(
        f"""
        SELECT f.path, f.package_name, f.class_skeleton, COUNT(s.id) AS sym_count
        FROM files f
        JOIN symbols s ON s.file_path = f.path
        WHERE f.file_role = ? AND f.summary IS NULL
        GROUP BY f.path
        HAVING sym_count >= 1
        ORDER BY {order}
        """,
        (role,),
    ).fetchall()


def _summarize_group(
    conn: sqlite3.Connection,
    active_llm: LLMClientProtocol,
    settings: Settings,
    embedder: EmbedderProtocol,
    rows: list[sqlite3.Row],
    system_prompt: str,
    max_summaries: int,
    memory_guard: MemoryGuard | None,
    group_label: str,
) -> tuple[int, int]:
    """Summarize one role group balanced across modules. Returns (generated, remaining)."""
    by_module: dict[str, list[sqlite3.Row]] = {}
    for r in rows:
        mod = r["path"].split("/", 1)[0]
        by_module.setdefault(mod, []).append(r)

    selected: list[sqlite3.Row] = []
    buckets = [by_module[m] for m in sorted(by_module.keys())]
    idx = 0
    while len(selected) < max_summaries and any(idx < len(b) for b in buckets):
        for b in buckets:
            if idx < len(b):
                selected.append(b[idx])
                if len(selected) >= max_summaries:
                    break
        idx += 1

    workers = max(1, settings.summary_workers)
    if len(selected) > 1000:
        logger.warning(
            "%d files to summarize — with %d worker(s) this phase may run for hours "
            "(duration grows with file count and LLM latency). Use a smaller "
            "--max-summaries to cap it; the remaining files will be summarized by "
            "subsequent runs.",
            len(selected),
            workers,
        )
    logger.info(
        "Generating %s summaries for %d files across %d modules via %s (%d workers)...",
        group_label,
        len(selected),
        len(buckets),
        settings.summary_llm_model,
        workers,
    )
    outline_label = "Outline (section titles):" if group_label == "docs" else "Skeleton:"

    tasks: list[tuple[str, str, str, list[str], str]] = []
    for r in selected:
        fpath = r["path"]
        pkg = r["package_name"] or ""
        skel = r["class_skeleton"] or ""
        imp_rows = conn.execute(
            "SELECT imported_symbol FROM file_imports WHERE file_path = ? LIMIT 15",
            (fpath,),
        ).fetchall()
        imports_txt = ", ".join(ir["imported_symbol"] for ir in imp_rows)
        syms = conn.execute(
            """
            SELECT name, symbol_type, signature, doc, body_preview, LENGTH(body_preview) AS blen
            FROM symbols
            WHERE file_path = ? AND symbol_type != 'method_chunk'
            ORDER BY
                CASE
                    WHEN name LIKE 'get%' OR name LIKE 'set%' OR name LIKE 'is%' THEN 1
                    ELSE 0
                END,
                blen DESC
            LIMIT 20
            """,
            (fpath,),
        ).fetchall()
        sig_lines = []
        for s in syms:
            line = f"- {s['signature'] or s['name']}"
            if s["doc"]:
                line += f" // {s['doc'].splitlines()[0][:100]}"
            if s["body_preview"]:
                snippet = " ".join(s["body_preview"].splitlines()[:4])[:220]
                line += f"\n  {snippet}"
            sig_lines.append(line)
        user_prompt = (
            f"File: {fpath}\nPackage: {pkg}\n"
            + (f"Imports: {imports_txt}\n" if imports_txt else "")
            + (f"{outline_label}\n{skel[:700]}\n" if skel else "")
            + "Main symbols & snippets:\n"
            + "\n".join(sig_lines)
        )
        sym_names = [s["name"] for s in syms]
        tasks.append((fpath, pkg, skel, sym_names, user_prompt))

    generated = 0
    failed = 0
    summarize_start = time.perf_counter()
    batch_items: list[tuple[str, str, str, str, list[str]]] = []

    def _call_one(
        item: tuple[str, str, str, list[str], str],
    ) -> tuple[str, str, str, str, list[str]] | None:
        fp, pk, sk, snames, uprompt = item
        try:
            summary = active_llm.chat(
                system=system_prompt,
                user=uprompt,
                max_tokens=220,
                temperature=0.1,
                disable_thinking=True,
            )
        except Exception as exc:  # résilience : une erreur LLM ne tue pas la phase
            first_line = str(exc).splitlines()[0][:120] if str(exc) else "-"
            logger.warning("Summary failed for %s (%s: %s)", fp, type(exc).__name__, first_line)
            return None
        return (fp, pk, sk, summary, snames)

    def _log_progress() -> None:
        elapsed_min = max(1e-9, (time.perf_counter() - summarize_start) / 60.0)
        logger.info(
            "  Summarized %d/%d files (%.2f files/min)...",
            generated,
            len(tasks),
            generated / elapsed_min,
        )

    if workers == 1:
        for t in tasks:
            result = _call_one(t)
            if result is None:
                failed += 1
                continue
            batch_items.append(result)
            generated += 1
            if len(batch_items) >= 10:
                if memory_guard is not None:
                    memory_guard.check_now("summarize batch")
                _flush_summaries(conn, embedder, batch_items)
                batch_items.clear()
                _log_progress()
    else:
        pool = ThreadPoolExecutor(max_workers=workers)
        futures = [pool.submit(_call_one, t) for t in tasks]
        try:
            for fut in as_completed(futures):
                result = fut.result()
                if result is None:
                    failed += 1
                    continue
                batch_items.append(result)
                generated += 1
                if len(batch_items) >= 10:
                    if memory_guard is not None:
                        memory_guard.check_now("summarize batch")
                    _flush_summaries(conn, embedder, batch_items)
                    batch_items.clear()
                    _log_progress()
        except BaseException:
            # Ctrl+C / kill: drop queued tasks so shutdown is not blocked by
            # hundreds of pending LLM calls (only in-flight ones may finish).
            for fut in futures:
                fut.cancel()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)

    if failed:
        logger.warning(
            "%d/%d summaries failed (erreurs LLM) — ils restent non résumés et seront retentés au prochain run.",
            failed,
            len(tasks),
        )

    if batch_items:
        if memory_guard is not None:
            memory_guard.check_now("summarize batch")
        _flush_summaries(conn, embedder, batch_items)

    remaining = max(0, len(rows) - generated)
    return generated, remaining


def _generate_class_summaries(
    conn: sqlite3.Connection,
    settings: Settings,
    embedder: EmbedderProtocol,
    max_summaries: int = 60,
    llm: LLMClientProtocol | None = None,
    memory_guard: MemoryGuard | None = None,
) -> tuple[int, int]:
    """Generate concise business+technical summaries balanced across all modules.

    Two groups are summarized, code first then documentation, each with its own
    ``max_summaries`` budget: widening coverage to docs never steals budget from
    code summaries, so code-side retrieval stays comparable across versions.
    """
    own_llm: LLMClient | None = None
    active_llm: LLMClientProtocol
    if llm is None:
        own_llm = LLMClient(settings.summary_llm_base_url, settings.summary_llm_model)
        active_llm = own_llm
    else:
        active_llm = llm

    try:
        total_generated = 0
        total_remaining = 0

        code_rows = _select_unsummarized_rows(conn, "code")
        if code_rows:
            generated, remaining = _summarize_group(
                conn,
                active_llm,
                settings,
                embedder,
                code_rows,
                _CODE_SUMMARY_SYSTEM_PROMPT,
                max_summaries,
                memory_guard,
                "code",
            )
            total_generated += generated
            total_remaining += remaining
        else:
            logger.info("No unsummarized code files remaining.")

        doc_rows = _select_unsummarized_rows(conn, "doc")
        if doc_rows:
            generated, remaining = _summarize_group(
                conn,
                active_llm,
                settings,
                embedder,
                doc_rows,
                _DOC_SUMMARY_SYSTEM_PROMPT,
                max_summaries,
                memory_guard,
                "docs",
            )
            total_generated += generated
            total_remaining += remaining
        else:
            logger.info("No unsummarized doc files remaining.")

        return total_generated, total_remaining
    finally:
        if own_llm is not None and hasattr(own_llm, "close"):
            own_llm.close()


def _flush_summaries(
    conn: sqlite3.Connection,
    embedder: EmbedderProtocol,
    batch_items: list[tuple[str, str, str, str, list[str]]],
) -> None:
    texts = [
        _build_summary_embed_text(fpath, pkg, summary, sym_names)
        for fpath, pkg, _skel, summary, sym_names in batch_items
    ]
    vectors = embedder.embed_passages(texts, batch_size=32)

    with conn:
        for (fpath, pkg, skel, summary, _sym_names), vec in zip(batch_items, vectors, strict=True):
            conn.execute("UPDATE files SET summary = ? WHERE path = ?", (summary, fpath))
            conn.execute("DELETE FROM fts_files WHERE file_path = ?", (fpath,))
            conn.execute(
                "INSERT INTO fts_files(file_path, package_name, summary, skeleton) VALUES (?, ?, ?, ?)",
                (fpath, pkg, summary, skel),
            )

            old_ids = [
                r["item_id"]
                for r in conn.execute(
                    "SELECT item_id FROM vec_item_map WHERE file_path = ? AND item_type = 'file_summary'",
                    (fpath,),
                )
            ]
            if old_ids:
                ph = ",".join("?" for _ in old_ids)
                conn.execute(f"DELETE FROM vec_summaries WHERE item_id IN ({ph})", old_ids)
                conn.execute(f"DELETE FROM vec_item_map WHERE item_id IN ({ph})", old_ids)

            mcur = conn.execute(
                """
                INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash)
                VALUES (?, 'file_summary', ?, ?)
                """,
                (fpath, fpath, f"summary:{len(summary)}"),
            )
            item_id = mcur.lastrowid
            conn.execute(
                """
                INSERT INTO vec_summaries(item_id, embedding, ref_id, file_path)
                VALUES (?, ?, ?, ?)
                """,
                (item_id, pack_vector(vec), fpath, fpath),
            )


def get_stats(conn: sqlite3.Connection) -> dict:
    """Return summary counts from the SQLite index."""
    meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    files_by_role = {
        r["file_role"]: r["cnt"]
        for r in conn.execute("SELECT file_role, COUNT(*) AS cnt FROM files GROUP BY file_role")
    }
    return {
        "repo_root": meta.get("repo_root"),
        "last_indexed_commit": meta.get("last_indexed_commit"),
        "embedding_model": meta.get("embedding_model"),
        "embedding_dim": meta.get("embedding_dim"),
        "files_total": sum(files_by_role.values()),
        "files_by_role": files_by_role,
        "files_summarized": conn.execute(
            "SELECT COUNT(*) FROM files WHERE summary IS NOT NULL"
        ).fetchone()[0],
        "symbols": conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0],
        "imports": conn.execute("SELECT COUNT(*) FROM file_imports").fetchone()[0],
        "type_relations": conn.execute("SELECT COUNT(*) FROM type_relations").fetchone()[0],
        "ui_strings": conn.execute("SELECT COUNT(*) FROM ui_strings").fetchone()[0],
        "co_changes": conn.execute("SELECT COUNT(*) FROM co_changes").fetchone()[0],
        "commits": conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0],
        "symbol_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'symbol'"
        ).fetchone()[0],
        "summary_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'file_summary'"
        ).fetchone()[0],
        "commit_vectors": conn.execute(
            "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'commit'"
        ).fetchone()[0],
    }
