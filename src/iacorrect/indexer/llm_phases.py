"""Phases LLM de l'indexation : génération des messages de commit et des résumés de classes."""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.embeddings import pack_vector
from iacorrect.extractors import ExtractedSymbol, FileExtraction
from iacorrect.llm import LLMClient
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol, LLMClientProtocol
from iacorrect.vcs import CommitRecord, VcsBackend


def _ix():
    """Accès à la façade du paquet (ancre de namespace pour les patches tests)."""
    from iacorrect import indexer as _pkg

    return _pkg


logger = logging.getLogger(__name__)

#: Lot H1 — version du contexte structurel préfixé aux textes embedés.
#: Tout changement de sortie de :func:`_build_symbol_embed_text` DOIT bump
#: cette constante : les index dont la clé méta ``embed_context_version``
#: porte une version antérieure (ou absente — version 1 implicite) voient
#: tous leurs vecteurs de symboles re-embedés au run suivant, résumés et
#: vecteurs de fichier préservés (voir ``pipeline._finalize_index``).
#: Ne pas confondre avec ``OUTPUT_VERSIONS`` : la sortie d'extraction, elle,
#: ne change pas — seul le texte envoyé à l'embedder change.
EMBED_CONTEXT_VERSION = 2

#: Version implicitement portée par les index antérieurs à la clé méta
#: ``embed_context_version`` (textes sans contexte structurel).
_LEGACY_EMBED_CONTEXT_VERSION = "1"

#: Plafond global en caractères du texte embedé : le contexte structurel
#: préfixe le texte (il survit toujours à la troncature) et la fenêtre de
#: l'embedder est bornée (~512 tokens).
_EMBED_TEXT_MAX_CHARS = 2000


def _build_symbol_embed_text(ext: FileExtraction, sym: ExtractedSymbol) -> str:
    """Compact header with structural context so Javadoc and code body fit.

    Lot H1 (*Contextual Retrieval* sans LLM) : le texte embedé est préfixé
    par le contexte structurel du symbole — chemin relatif **complet**,
    hiérarchie (``package_name``) et ``title``/``description`` du
    frontmatter pour les chunks doc — afin que des symboles homonymes
    (deux ``Parser.java`` dans des répertoires distincts) deviennent
    distinguables. Le préfixe vient en premier : il survit toujours à la
    troncature globale ``_EMBED_TEXT_MAX_CHARS``.
    """
    header = [ext.path]
    if ext.package_name:
        header.append(ext.package_name)
    qual = f"{sym.parent_name}.{sym.name}".strip(".")
    header.append(f"{qual} ({sym.symbol_type})")
    parts = [" | ".join(header)]
    front = ext.frontmatter or {}
    fm_title = str(front.get("title") or "").strip()
    if fm_title:
        parts.append(f"Title: {fm_title[:200]}")
    fm_desc = str(front.get("description") or "").strip()
    if fm_desc:
        parts.append(f"Description: {fm_desc[:300]}")
    if sym.signature:
        parts.append(sym.signature[:260])
    if sym.doc:
        parts.append(f"Doc: {sym.doc[:400]}")
    if sym.body_preview:
        parts.append(sym.body_preview[:1400])
    return "\n".join(parts)[:_EMBED_TEXT_MAX_CHARS]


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
        own_llm = _ix().LLMClient(
            settings.summary_llm_base_url,
            settings.summary_llm_model,
            api_key=settings.summary_llm_api_key,
            reasoning_effort=settings.reasoning_effort,
        )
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
        own_llm = _ix().LLMClient(
            settings.summary_llm_base_url,
            settings.summary_llm_model,
            api_key=settings.summary_llm_api_key,
            reasoning_effort=settings.reasoning_effort,
        )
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
