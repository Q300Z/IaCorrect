"""Registre des commandes et handlers de dispatch (P2-5).

Extrait de l'ancien ``_dispatch`` de ``iacorrect/cli.py`` : chaque branche
``if args.command == ...`` devient un handler ``_handle_*`` enregistré dans
``COMMANDS`` ; ``_dispatch`` reste le point d'entrée (patchable par les
tests). Les symboles monkeypatchés sur le paquet (``make_embedder``,
``analyze_issue``, ``_require_index``) sont résolus via ``iacorrect.cli``
au moment de l'appel.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

import iacorrect.cli as pkg
from iacorrect.benchmark import run_benchmark
from iacorrect.compare import run_comparison
from iacorrect.completion import render_completion
from iacorrect.config import Settings, WorkspaceConfig, migrate_legacy_db_name
from iacorrect.db import connect
from iacorrect.docs import CORPUS_WEIGHT, fuse_hits_rrf, index_corpus, search_corpora
from iacorrect.index_lock import IndexRunLock
from iacorrect.indexer import get_stats, get_storage_stats, index_repository
from iacorrect.ltr import LtrModel
from iacorrect.memory_guard import MemoryGuard
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import HybridRetriever, annotate_staleness
from iacorrect.workspace import WorkspaceRetriever

from .config_cmd import _cmd_config_init, _cmd_config_show, _cmd_config_validate
from .doctor_cmd import _cmd_doctor
from .errors import CliError
from .support import (
    _LOW_RELEVANCE_SIM,
    _apply_analyze_overrides,
    _apply_cli_overrides,
    _apply_profile,
    _apply_search_overrides,
    _assert_index_embedding_matches,
    _confirm_summarize_parallel,
    _embeddings_backend_status,
    _ensure_default_toml,
    _format_cell,
    _is_low_relevance,
    _maybe_hint_widen_roles,
    _maybe_start_gpu_sidecar,
    _open_readonly,
    _refresh_index_before_search,
    _resolve_settings,
    _warn_db_env_ignored,
    _warn_ignored_flags,
    _warn_index_repo_mismatch,
)


def _handle_completion(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``completion`` (ex-branche de ``_dispatch``)."""

    print(render_completion(args.shell), end="")
    return


def _handle_config(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``config`` (ex-branche de ``_dispatch``)."""

    action = getattr(args, "action", "show")
    if action == "init":
        _cmd_config_init(args)
    elif action == "validate":
        _cmd_config_validate(args, ws)
    else:
        _cmd_config_show(args, ws)
    return


def _handle_index(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``index`` (ex-branche de ``_dispatch``)."""

    # --- --summarize / -y effectifs : les drapeaux CLI priment sur le toml
    # ([index].summarize / [index].assume_yes), qui prime sur les défauts.
    profile_name = getattr(args, "profile", None)
    if args.all_projects and ws is not None and ws.projects:
        ref_settings = ws.settings_for_project(next(iter(ws.projects)))
        if profile_name:
            # URL-3 : le profil nommé influence aussi la confirmation.
            _apply_profile(ref_settings, ws, profile_name)
    else:
        ref_settings = _resolve_settings(
            ws, args.project, args.repo, args.db, args.config,
            profile=profile_name,
        )
    eff_summarize = args.summarize if args.summarize is not None else ref_settings.index_summarize
    eff_yes = args.yes if args.yes is not None else ref_settings.index_assume_yes
    if eff_summarize and not eff_yes:
        target_model = args.summary_model or ref_settings.summary_llm_model
        target_workers = (
            args.workers if args.workers is not None else ref_settings.summary_workers
        )
        target_url = args.summary_url or ref_settings.summary_llm_base_url
        if not _confirm_summarize_parallel(target_model, target_url, target_workers):
            print("Opération annulée.", file=sys.stderr)
            return

    if args.all_projects:
        if ws is None:
            parser.error("--all requires --config or iacorrect.toml in current directory")
        results = {}
        embedders: dict[tuple[str, Path, str | None, str | None], EmbedderProtocol] = {}
        profile_name = getattr(args, "profile", None)

        def _all_project_settings(pname: str) -> Settings:
            s = ws.settings_for_project(pname, respect_db_env=False)
            if profile_name:
                # URL-3 : profil nommé au-dessus du toml, sous les CLI.
                _apply_profile(s, ws, profile_name)
            return _apply_cli_overrides(s, args)

        guard_settings = (
            _all_project_settings(next(iter(ws.projects))) if ws.projects else Settings.from_toml()
        )
        _maybe_start_gpu_sidecar(guard_settings)
        with (
            IndexRunLock(repo_hint=f"multi-projet : {ws.root_dir}"),
            MemoryGuard.from_settings(guard_settings, hard_kill=True) as guard,
        ):
            for pname in ws.projects:
                s = _all_project_settings(pname)
                # Convention 2026-12-21 (v3) : l'index hérité index.db
                # porte désormais le nom du projet (renommage atomique) —
                # jamais sur un chemin explicite (toml [projects.*].db_path).
                if not s.db_path_explicit:
                    s.db_path = migrate_legacy_db_name(s.db_path, pname)
                print(
                    f"[IaCorrect] Embeddings [{pname}] : {_embeddings_backend_status(s)}",
                    file=sys.stderr,
                )
                key = (
                    s.embedding_model, s.cache_dir, s.embedding_url, s.embedding_api_key
                )
                shared_embedder = embedders.get(key)
                if shared_embedder is None:
                    shared_embedder = pkg.make_embedder(
                        s.embedding_model, s.cache_dir, s.embedding_url,
                        api_key=s.embedding_api_key,
                    )
                    embedders[key] = shared_embedder
                results[pname] = index_repository(
                    s,
                    full=args.full,
                    force_reembed=args.force_reembed,
                    summarize=s.index_summarize,
                    max_summaries=s.index_max_summaries,
                    generate_commit_messages=s.index_generate_commit_messages,
                    max_generated_commit_messages=s.index_max_commit_messages,
                    embedder=shared_embedder,
                    memory_guard=guard,
                )
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        s = _apply_cli_overrides(
            _resolve_settings(ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None)), args
        )
        # Convention 2026-12-21 (v3) : l'index hérité index.db porte
        # désormais le nom du projet (renommage atomique ; nom du projet
        # connu ici dans les deux cas — clé [projects.*] ou nom du dossier
        # racine). Un chemin explicite (--db, IACORRECT_DB_PATH, toml
        # db_path) est un contrat : aucune migration (db_path_explicit).
        if not s.db_path_explicit:
            s.db_path = migrate_legacy_db_name(
                s.db_path, getattr(args, "project", None) or s.project_root.name
            )
        if ws is None:
            _ensure_default_toml(s)
        _maybe_start_gpu_sidecar(s)
        print(f"[IaCorrect] Embeddings : {_embeddings_backend_status(s)}", file=sys.stderr)
        with (
            IndexRunLock(repo_hint=str(s.repo_dir)),
            MemoryGuard.from_settings(s, hard_kill=True) as guard,
        ):
            res = index_repository(
                s,
                full=args.full,
                force_reembed=args.force_reembed,
                summarize=s.index_summarize,
                max_summaries=s.index_max_summaries,
                generate_commit_messages=s.index_generate_commit_messages,
                max_generated_commit_messages=s.index_max_commit_messages,
                memory_guard=guard,
            )
        print(json.dumps(res, indent=2, ensure_ascii=False))


def _handle_docs(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``docs`` (Lot F2) : indexation de corpus.

    Chaque corpus (argument ou ``[docs].paths``) est indexé dans sa propre
    base — ``<dossier de l'index>/corpus/<slug>.db`` — sans jamais écrire
    dans le corpus lui-même. Les phases LLM sont désactivées (pas
    d'obligation d'inférence pour indexer un corpus).
    """

    s = _resolve_settings(
        ws,
        getattr(args, "project", None),
        getattr(args, "repo", None),
        getattr(args, "db", None),
        getattr(args, "config", None),
        profile=getattr(args, "profile", None),
    )
    corpus_paths: list[Path] = [Path(p) for p in (args.paths or [])]
    if not corpus_paths:
        corpus_paths = list(s.docs_paths)
    if not corpus_paths:
        raise CliError(
            "Aucun corpus à indexer.\n"
            "  Indiquez un répertoire : iacorrect docs /chemin/vers/corpus\n"
            "  ou déclarez [docs] dans iacorrect.toml :\n"
            "    [docs]\n"
            '    enabled = true\n    paths = ["~/docs"]'
        )

    _maybe_start_gpu_sidecar(s)
    embedder = pkg.make_embedder(
        s.embedding_model, s.cache_dir, s.embedding_url, api_key=s.embedding_api_key
    )
    for corpus in corpus_paths:
        corpus_path = Path(corpus).expanduser().resolve()
        print(f"[IaCorrect] Corpus : {corpus_path}", file=sys.stderr)
        with (
            IndexRunLock(repo_hint=f"corpus : {corpus_path}"),
            MemoryGuard.from_settings(s, hard_kill=True) as guard,
        ):
            res = index_corpus(
                s,
                corpus_path,
                full=args.full,
                force_reembed=args.force_reembed,
                embedder=embedder,
                memory_guard=guard,
            )
        print(json.dumps(res, indent=2, ensure_ascii=False))


def _handle_stats(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``stats`` (ex-branche de ``_dispatch``)."""

    _warn_ignored_flags("stats", args)
    include_storage = bool(getattr(args, "storage", False))
    if args.all_projects:
        if ws is None:
            parser.error("--all requires --config or iacorrect.toml in current directory")
        all_stats = {}
        for pname in ws.projects:
            s = ws.settings_for_project(pname)
            conn = _open_readonly(s)
            try:
                stats = get_stats(conn)
                if include_storage:
                    stats["storage"] = get_storage_stats(conn, s.db_path)
                all_stats[pname] = stats
            finally:
                conn.close()
        print(json.dumps(all_stats, indent=2, ensure_ascii=False))
    else:
        s = _resolve_settings(ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None))
        _warn_index_repo_mismatch(s)
        conn = _open_readonly(s)
        try:
            stats = get_stats(conn)
            if include_storage:
                stats["storage"] = get_storage_stats(conn, s.db_path)
            print(json.dumps(stats, indent=2, ensure_ascii=False))
        finally:
            conn.close()


def _handle_doctor(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``doctor`` (ex-branche de ``_dispatch``)."""

    _cmd_doctor(args, ws)


def _handle_query(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``query`` (ex-branche de ``_dispatch``)."""

    _warn_ignored_flags("query", args)
    s = _resolve_settings(ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None))
    # Réglage persistant [query].max_rows : le drapeau CLI --max-rows prime.
    if getattr(args, "max_rows", None) is not None:
        s.query_max_rows = args.max_rows
    _warn_index_repo_mismatch(s)
    sql = args.sql.strip()
    if not sql:
        raise CliError("--sql : requête SQL vide.")
    first_word = sql.lstrip("(\t ").split(None, 1)[0].upper().rstrip(";")
    if first_word not in {"SELECT", "WITH", "PRAGMA", "EXPLAIN"}:
        raise CliError(
            "Requête non autorisée : la console query est en lecture seule "
            "(SELECT, WITH, PRAGMA, EXPLAIN uniquement)."
        )
    conn = _open_readonly(s)
    try:
        try:
            cur = conn.execute(sql)
        except sqlite3.Error as exc:
            raise CliError(
                f"Requête SQL en échec : {exc}\n  Vérifiez la syntaxe et les noms "
                "de tables/colonnes (PRAGMA table_info(<table>) pour explorer le schéma)."
            ) from exc
        columns = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchall() if columns else []
        truncated = bool(s.query_max_rows) and len(rows) > s.query_max_rows
        if truncated:
            rows = rows[: s.query_max_rows]
        if args.json:
            print(
                json.dumps(
                    {
                        "columns": columns,
                        "rows": [dict(zip(columns, row, strict=False)) for row in rows],
                        "truncated": truncated,
                    },
                    indent=2,
                    ensure_ascii=False,
                    default=str,
                )
            )
            return
        if not columns:
            print("(aucune colonne retournée)")
            return
        rendered = [[_format_cell(value) for value in row] for row in rows]
        widths = [
            max(len(columns[i]), *(len(row[i]) for row in rendered))
            if rendered
            else len(columns[i])
            for i in range(len(columns))
        ]
        header = "  ".join(col.ljust(widths[i]) for i, col in enumerate(columns))
        print(header)
        print("  ".join("-" * w for w in widths))
        for row in rendered:
            print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
        if truncated:
            print(
                f"… ({s.query_max_rows} lignes affichées sur un total supérieur ; "
                "--max-rows 0 pour tout voir, --json pour un export complet)",
                file=sys.stderr,
            )
    finally:
        conn.close()


def _granular_settings(
    ws: WorkspaceConfig | None,
    args: argparse.Namespace,
    command: str,
) -> Settings:
    """Résolution commune des outils granulaires P2-10 (index seul, sans LLM)."""
    _warn_ignored_flags(command, args)
    s = _resolve_settings(
        ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None)
    )
    _warn_index_repo_mismatch(s)
    return s


def _handle_find_references(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de ``find-references`` — références exactes d'un symbole (P2-10).

    Outil granulaire 100 % SQL (FTS5) : aucun embedder, aucun LLM — démarrage
    immédiat pour les agents qui ciblent un symbole connu.
    """
    s = _granular_settings(ws, args, "find-references")
    conn = _open_readonly(s)
    try:
        rows = HybridRetriever(conn, None).find_references(args.symbol, limit=args.limit)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
        return
    if not rows:
        print(f"(aucune référence trouvée pour « {args.symbol} »)")
        return
    for r in rows:
        parent = str(r.get("parent_name") or "").strip()
        name = str(r.get("name") or "")
        sym = f"{parent}.{name}" if parent else name
        print(f"- {r['file_path']}:{r['start_line']}-{r['end_line']}  {sym}")


def _handle_find_implementations(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de ``find-implementations`` — héritiers/implémenteurs (P2-10).

    Outil granulaire 100 % SQL (``type_relations``) : aucun embedder, aucun LLM.
    """
    s = _granular_settings(ws, args, "find-implementations")
    conn = _open_readonly(s)
    try:
        rows = HybridRetriever(conn, None).find_implementations(
            args.type_name, limit=args.limit
        )
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
        return
    if not rows:
        print(f"(aucune implémentation trouvée pour « {args.type_name} »)")
        return
    for r in rows:
        print(
            f"- {r['file_path']}  {r.get('source_class') or '?'} "
            f"{r.get('relation') or '?'} {r.get('target_type') or '?'}"
        )


def _handle_skeleton(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de ``skeleton`` — squelette de classe d'un fichier (P2-10).

    Outil granulaire 100 % SQL : aucun embedder, aucun LLM. Le chemin est
    relatif à la racine du dépôt indexé (colonne ``files.path``).
    """
    s = _granular_settings(ws, args, "skeleton")
    conn = _open_readonly(s)
    try:
        row = conn.execute(
            "SELECT class_skeleton FROM files WHERE path = ?", (args.file,)
        ).fetchone()
    finally:
        conn.close()
    skeleton = str(row["class_skeleton"]) if row and row["class_skeleton"] else None
    if args.json:
        print(json.dumps({"file": args.file, "skeleton": skeleton}, indent=2, ensure_ascii=False))
        return
    if skeleton is None:
        raise CliError(
            f"aucun squelette indexé pour « {args.file} » — chemin relatif à la "
            "racine du dépôt (vérifiez-le via find-references ou iacorrect_query : "
            "SELECT path FROM files WHERE path LIKE ...)."
        )
    print(skeleton)


def _handle_ui_strings(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de ``ui-strings`` — recherche dans les chaînes UI indexées (P2-10).

    Outil granulaire 100 % SQL (``ui_strings``) : aucun embedder, aucun LLM.
    """
    s = _granular_settings(ws, args, "ui-strings")
    conn = _open_readonly(s)
    try:
        sql = "SELECT file_path, line, kind, key, text FROM ui_strings WHERE (text LIKE ? OR key LIKE ?)"
        params: list[object] = [f"%{args.query}%", f"%{args.query}%"]
        if args.file:
            sql += " AND file_path = ?"
            params.append(args.file)
        sql += " ORDER BY file_path, line LIMIT ?"
        params.append(args.limit)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))
        return
    if not rows:
        print(f"(aucune chaîne UI ne correspond à « {args.query} »)")
        return
    for r in rows:
        text = " ".join(str(r.get("text") or "").split())
        if len(text) > 160:
            text = text[:157] + "…"
        key = str(r.get("key") or "")
        print(f"- {r['file_path']}:{r['line']}  [{r.get('kind') or '?'}] {key} = {text}")


def _handle_search(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``search`` (ex-branche de ``_dispatch``)."""

    s = _apply_search_overrides(
        _apply_cli_overrides(
            _resolve_settings(ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None)), args
        ),
        args,
    )
    is_workspace_search = ws is not None and args.project and args.with_deps
    scope_list = [
        p for p in (s.search_scope or "").split(",") if p.strip()
    ] or None
    if not is_workspace_search:
        # Check before loading the embedding model (~600 MB) to fail fast.
        pkg._require_index(s)
        _warn_index_repo_mismatch(s)
    with MemoryGuard.from_settings(s, hard_kill=True) as guard:
        # Pas d'ensure/lancement du sidecar GPU ici (décision 2026-12-21) :
        # la fraîcheur d'index est désactivée par défaut et ``search`` ne doit
        # jamais sonder ni démarrer de serveur. Le backend est résolu par
        # ``make_embedder`` (sonde détection unique mémoïsée par processus,
        # puis repli CPU) — même identité que ``index``.
        embedder = pkg.make_embedder(
        s.embedding_model, s.cache_dir, s.embedding_url, api_key=s.embedding_api_key
    )
        # Freshness gate: re-index changed files before searching so returned
        # line spans match the current on-disk state (skip on --no-reindex and
        # for multi-project workspace search, which spans several DBs).
        if not is_workspace_search and not s.search_no_reindex:
            _refresh_index_before_search(s, embedder, guard)
        if not is_workspace_search:
            # After the freshness gate: a mismatch would have forced a rebuild
            # already; this catches --no-reindex and stale indexes instead of
            # silently returning cross-space results.
            _assert_index_embedding_matches(s)
        if is_workspace_search and ws is not None:
            with WorkspaceRetriever(ws, args.project, embedder) as retriever:
                hits = retriever.search_files(
                    lexical_query=args.query,
                    semantic_query=args.query,
                    mode=s.search_mode,
                    top_k=s.search_top,
                    include_tests=s.search_include_tests,
                    include_docs=s.search_include_docs,
                    search_scope=scope_list,
                )
                # Lot E parity: flag results whose file changed on disk since
                # it was indexed. Workspace search spans several DBs, so the
                # annotation is done per project DB inside the retriever.
                retriever.annotate_staleness(hits)
        else:
            # H4 : modèle LTR optionnel ([search].ltr_model / --ltr). Un modèle
            # posé bascule le mode hybrid_graph en hybrid_graph_ltr (re-classement
            # post-fusion) ; le workspace search (multi-DB) n'est pas couvert en v1.
            ltr_model = None
            search_mode = s.search_mode
            if s.search_ltr_model:
                ltr_model = LtrModel.load(s.search_ltr_model)
                if search_mode == "hybrid_graph":
                    search_mode = "hybrid_graph_ltr"
            if is_workspace_search and ltr_model is not None:
                print(
                    "Warning: --ltr/[search].ltr_model ignoré pour la recherche "
                    "workspace (multi-projets) — H4 v1 : projet unique.",
                    file=sys.stderr,
                )
                ltr_model = None
            conn = _open_readonly(s)
            try:
                retriever_single = HybridRetriever(conn, embedder, ltr_model=ltr_model)
                hits = retriever_single.search_files(
                    lexical_query=args.query,
                    semantic_query=args.query,
                    mode=search_mode,
                    top_k=s.search_top,
                    include_tests=s.search_include_tests,
                    include_docs=s.search_include_docs,
                    search_scope=scope_list,
                )
                # Flag results whose file changed on disk since it was indexed.
                annotate_staleness(conn, hits, s.repo_dir)
            finally:
                conn.close()

        # Lot F3 : fusion projet + corpus externes déclarés ([docs].enabled).
        # RRF sur les rangs — les scores internes des bases (FTS/vectoriel/
        # graphes) ne sont pas comparables entre le projet et un corpus. Les
        # bases de corpus sont ouvertes en lecture seule : aucune écriture.
        if s.docs_enabled and not getattr(args, "no_docs_corpus", False):
            corpus_lists = [
                (CORPUS_WEIGHT, corpus_hits)
                for _slug, _corpus_root, corpus_hits in search_corpora(
                    s,
                    embedder,
                    args.query,
                    top_k=s.search_top,
                    mode=s.search_mode,
                    warn=lambda message: print(f"[IaCorrect] {message}", file=sys.stderr),
                )
            ]
            if corpus_lists:
                hits = fuse_hits_rrf([(1.0, hits), *corpus_lists], top_k=s.search_top)

    # Seuils de score (toml [search].min_score/max_score ou --min-score/--max-score) :
    # fenêtrage sur le score **final** des hits — après fusion RRF le cas échéant,
    # donc sur l'échelle effectivement affichée. Indépendant de --min-sim (qui
    # porte sur la similarité vectorielle brute, pas sur le score de fusion).
    min_score = s.search_min_score
    max_score = s.search_max_score
    if min_score is not None or max_score is not None:
        before = len(hits)
        hits = [
            h
            for h in hits
            if (min_score is None or h.score >= min_score)
            and (max_score is None or h.score <= max_score)
        ]
        dropped = before - len(hits)
        if dropped:
            bounds = []
            if min_score is not None:
                bounds.append(f">= {min_score}")
            if max_score is not None:
                bounds.append(f"<= {max_score}")
            print(
                f"[IaCorrect] score hors fenêtre ({' et '.join(bounds)}) : "
                f"{dropped} résultat(s) filtré(s).",
                file=sys.stderr,
            )

    min_sim = s.search_min_sim
    dropped = 0
    if min_sim is not None:
        kept = [h for h in hits if not _is_low_relevance(h, min_sim)]
        dropped = len(hits) - len(kept)
        if dropped:
            print(
                f"[IaCorrect] --min-sim {min_sim} : "
                f"{dropped} résultat(s) à faible pertinence filtré(s).",
                file=sys.stderr,
            )
        hits = kept
    elif hits and all(_is_low_relevance(h, _LOW_RELEVANCE_SIM) for h in hits):
        sims = [h.vector_similarity for h in hits if h.vector_similarity is not None]
        sim_txt = f" (similarité max ≈ {max(sims):.2f})" if sims else ""
        print(
            f"[IaCorrect] ⚠ Aucun résultat fortement pertinent{sim_txt} : ces fichiers "
            "ne correspondent ni lexicalement ni sémantiquement de façon fiable.\n"
            "  Vérifiez la requête ; --min-sim 0.45 filtrera automatiquement ces faux positifs.",
            file=sys.stderr,
        )

    if getattr(args, "json", False):
        payload = [
            {
                "project": h.project,
                "file_path": h.file_path,
                "start_line": h.start_line if h.symbol_id is not None else None,
                "end_line": h.end_line if h.symbol_id is not None else None,
                "symbol_name": h.symbol_name,
                "parent_name": h.parent_name,
                "symbol_type": h.symbol_type,
                "signature": h.signature,
                "score": round(h.score, 6),
                "vector_similarity": (
                    round(h.vector_similarity, 4) if h.vector_similarity is not None else None
                ),
                "sources": h.sources,
                "stale": h.stale,
                # Lot F3 : provenance multi-corpus (vides en recherche projet seule).
                "corpus": h.corpus,
                "source_url": h.source_url,
            }
            for h in hits
        ]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if not hits:
            indexed_count = 0
            test_count = 0
            doc_count = 0
            if s.db_path.is_file():
                c_chk = connect(s.db_path, read_only=True, immutable=s.immutable_reads)
                try:
                    indexed_count = int(
                        c_chk.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                    )
                    test_count = int(
                        c_chk.execute(
                            "SELECT COUNT(*) FROM files WHERE file_role = 'test'"
                        ).fetchone()[0]
                    )
                    doc_count = int(
                        c_chk.execute(
                            "SELECT COUNT(*) FROM files WHERE file_role = 'doc'"
                        ).fetchone()[0]
                    )
                finally:
                    c_chk.close()

            def _widen_flags() -> list[str]:
                """Flags whose role has indexable files NOT already included.

                Suggesting --include-docs on a test-only corpus (or any flag
                whose role is already covered / absent) is misleading noise.
                """
                return [
                    flag
                    for flag, needed in (
                        ("--include-tests", test_count > 0 and not s.search_include_tests),
                        ("--include-docs", doc_count > 0 and not s.search_include_docs),
                    )
                    if needed
                ]

            if indexed_count == 0:
                print(
                    "L'index est vide (0 fichier indexé) — vérifiez les exclusions ou extensions supportées."
                )
            elif dropped:
                widen = _widen_flags()
                include_hint = f", ou utilisez {' ou '.join(widen)}" if widen else ""
                print(
                    f"Aucun résultat au-dessus du seuil --min-sim {min_sim} — "
                    f"abaissez le seuil, vérifiez la requête{include_hint}."
                )
            else:
                print("Aucun résultat trouvé.")
                # Only suggest widening when the index actually contains files
                # of a role not yet included; otherwise the code-only search
                # already covers the whole corpus.
                widen = _widen_flags()
                if widen:
                    print(
                        "Astuce : relancez avec "
                        f"{' et '.join(widen)} (ou --all-roles) pour inclure "
                        "les tests et la documentation dans la recherche."
                    )
        for i, h in enumerate(hits, start=1):
            proj_tag = f"[{h.project}] " if h.project else ""
            # Lot F3 : provenance corpus externe (slug) + URL source du frontmatter.
            corpus_tag = f"[corpus:{h.corpus}] " if h.corpus else ""
            loc = (
                f"{h.file_path}:{h.start_line}-{h.end_line}"
                if h.symbol_id is not None
                else h.file_path
            )
            sym_tag = f" ({h.symbol_name})" if h.symbol_name else ""
            sim_tag = (
                f", sim={h.vector_similarity:.2f}" if h.vector_similarity is not None else ""
            )
            stale_tag = (
                "  ⚠ DÉSYNCHRONISÉ — fichier modifié depuis l'index, "
                "relire le fichier avant de croire le span"
                if h.stale
                else ""
            )
            print(
                f"{i:2d}. {proj_tag}{corpus_tag}{loc}{sym_tag}  "
                f"(score={h.score:.4f}{sim_tag}, via={','.join(h.sources)}){stale_tag}"
            )
            if h.source_url:
                print(f"      source: {h.source_url}")
            if getattr(args, "explain", False) and h.signature:
                print(f"      sig: {h.signature[:120]}")

        stale_n = sum(1 for h in hits if h.stale)
        if stale_n:
            print(
                f"[IaCorrect] ⚠ {stale_n}/{len(hits)} résultat(s) désynchronisé(s) : le fichier "
                "a changé après indexation — relisez-le avant de vous fier au span. "
                "`iacorrect index` resynchronise ; search le fait désormais "
                "automatiquement (désactivable via --no-reindex).",
                file=sys.stderr,
            )

        # Targeted hint: query mentions tests/docs/config but all hits are code.
        if hits and not s.search_include_tests:
            _maybe_hint_widen_roles(args.query, hits)


def _handle_analyze(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``analyze`` (ex-branche de ``_dispatch``)."""

    s = _apply_analyze_overrides(
        _apply_cli_overrides(
            _resolve_settings(ws, args.project, args.repo, args.db, args.config, profile=getattr(args, "profile", None)), args
        ),
        args,
    )
    if not (ws is not None and args.project and args.with_deps):
        pkg._require_index(s)
        _warn_index_repo_mismatch(s)
        _maybe_start_gpu_sidecar(s)
        _assert_index_embedding_matches(s)
    with MemoryGuard.from_settings(s, hard_kill=True) as guard:
        if ws is not None and args.project and args.with_deps:
            res = pkg.analyze_issue(
                args.issue,
                s,
                top_k=s.analyze_top,
                max_tool_turns=s.analyze_max_tool_turns,
                workspace=ws,
                project_name=args.project,
                memory_guard=guard,
                report_template=s.analyze_report_template,
                no_code=s.analyze_no_code,
            )
        else:
            res = pkg.analyze_issue(
                args.issue,
                s,
                top_k=s.analyze_top,
                max_tool_turns=s.analyze_max_tool_turns,
                memory_guard=guard,
                report_template=s.analyze_report_template,
                no_code=s.analyze_no_code,
            )
    if args.json:
        # P1 : export machine complet (zéro rupture : le rapport texte reste
        # le défaut sans --json).
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
        return
    print("=== PASS 1 (LLM Query Plan) ===")
    print(json.dumps(res["pass1"], indent=2, ensure_ascii=False))
    # P2-8 : niveau de confiance des candidats (``low`` → ticket probablement
    # hors périmètre : ne pas inventer de diagnostic).
    print(f"\n=== CONFIDENCE ===\n{res.get('confidence', 'unknown')}")
    print("\n=== CANDIDATES ===")
    for c in res["candidates"]:
        proj_tag = f"[{c['project']}] " if c.get("project") else ""
        print(
            f"- {proj_tag}{c['file_path']}:{c['start_line']}-{c['end_line']} "
            f"[{c['symbol']}] ({','.join(c['sources'])})"
        )
    print("\n=== PASS 2 (Diagnosis) ===")
    print(res["diagnosis"])


def _handle_benchmark(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``benchmark`` (ex-branche de ``_dispatch``)."""

    # Toml-first : `Settings()` nu ignorait iacorrect.toml (résolution CWD →
    # convention nom du dossier) et créait un index fantôme à côté de
    # l'index réel (ex. [projects.*] qui épingle un nom différent).
    # `from_toml()` charge le toml (IACORRECT_CONFIG / CWD) ; sans toml le
    # comportement est strictement inchangé (repli sur les défauts).
    settings = Settings.from_toml()
    ltr_model = None
    if getattr(args, "ltr", None):
        # H4 : mesure go/no-go — évalue hybrid_graph_ltr en parallèle des
        # modes de base (aucun mode existant n'est modifié : zéro rupture).
        ltr_model = LtrModel.load(args.ltr)
    res = run_benchmark(
        settings,
        limit=args.limit,
        queries_file=Path(args.queries) if args.queries else None,
        ltr_model=ltr_model,
    )
    if args.json:
        # Lot D : export machine complet (zéro rupture : le tableau texte
        # reste le défaut sans --json).
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
        return
    print(f"Evaluated on {res['cases_count']} real historical commits:\n")
    header = (
        f"{'Mode':<14} | {'Prec@5':>7} | {'Prec@10':>8} | {'Recall@5':>9} | {'Recall@10':>10} | "
        f"{'Recall@20':>10} | {'Any@10':>7} | {'MRR':>6} | {'Avg ms':>7}"
    )
    print(header)
    print("-" * len(header))
    for mode, m in res["modes"].items():
        print(
            f"{mode:<14} | {m['precision_at_5']:>7.1%} | {m['precision_at_10']:>8.1%} | "
            f"{m['recall_at_5']:>9.1%} | {m['recall_at_10']:>10.1%} | "
            f"{m['recall_at_20']:>10.1%} | {m['any_hit_at_10']:>7.1%} | "
            f"{m['mrr']:>6.3f} | {m['avg_ms']:>7.1f}"
        )


def _handle_ltr_train(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``ltr-train`` (H4) : minage + entraînement.

    Mine les commits Git réels (règles leak-free du benchmark), entraîne une
    régression logistique sur split **temporel**, évalue le modèle sur les cas
    les plus récents et sauve le modèle JSON pour ``search --ltr``.
    """
    from iacorrect.ltr_train import train_and_evaluate

    s = _apply_cli_overrides(
        _resolve_settings(
            ws, args.project, args.repo, args.db, args.config,
            profile=getattr(args, "profile", None),
        ),
        args,
    )
    if s.repo_dir is None or s.db_path is None:
        raise CliError(
            "ltr-train : dépôt et base nécessaires — passez --repo/--db ou un "
            "iacorrect.toml avec project_root."
        )
    report = train_and_evaluate(
        s,
        out_path=Path(args.out).expanduser().resolve(),
        pool=args.pool,
        epochs=args.epochs,
        lr=args.lr,
        l2=args.l2,
        train_frac=args.train_frac,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    hb = report["holdout_before"]
    ha = report["holdout_after"]
    print(f"Modèle LTR sauvegardé : {report['model_path']}")
    print(
        f"  entraînement : {report['n_samples_train']} échantillons "
        f"({report['n_pos_train']} positifs) issus de {report['n_cases_train']} cas "
        f"(split temporel, holdout = {report['n_cases_holdout']} cas)"
    )
    print(f"  holdout avant (fusion)     : r@10 = {hb['recall_at_10']:.4f}  mrr = {hb['mrr']:.4f}")
    print(f"  holdout après (re-classement) : r@10 = {ha['recall_at_10']:.4f}  mrr = {ha['mrr']:.4f}")
    print(f"  poids : {report['weights']}  biais = {report['bias']}")
    print(f"  durée entraînement : {report['train_seconds']} s")


def _handle_compare(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Handler de la sous-commande ``compare`` (ex-branche de ``_dispatch``)."""

    # Toml-first : même correctif que ``benchmark`` — le toml du dépôt
    # (IACORRECT_CONFIG / CWD) doit gouverner le choix de l'index.
    settings = Settings.from_toml()
    res = run_comparison(settings, max_turns=args.max_turns)
    if args.json:
        # Lot D : export machine complet (zéro rupture : le tableau texte
        # reste le défaut sans --json).
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
        return
    header = (
        f"{'Ticket':<6} | {'Mode':<10} | {'Files':>5} | {'Facts':>5} | {'LLM':>3} | {'Tools':>5} | "
        f"{'Prompt':>7} | {'Cached':>7} | {'PeakCtx':>7} | {'Total':>7} | {'Time(s)':>7}"
    )
    print("\n" + header)
    print("-" * len(header))
    for t in res["tickets"]:
        for mode in ("indexed", "unindexed"):
            d = t[mode]
            m = d["metrics"]
            tgt = f"{d['hits']}/{d['targets']}"
            fct = f"{d['fact_hits']}/{d['fact_total']}"
            print(
                f"{t['id']:<6} | {mode:<10} | {tgt:>5} | {fct:>5} | {m['llm_calls']:>3d} | {m['tool_calls']:>5d} | "
                f"{m['prompt_tokens']:>7d} | {m['cached_tokens']:>7d} | {m['peak_prompt_tokens']:>7d} | "
                f"{m['total_tokens']:>7d} | {m['elapsed_s']:>7.1f}"
            )
    print("-" * len(header))
    for mode in ("indexed", "unindexed"):
        tot = res["totals"][mode]
        tgt = f"{tot['hits']}/{tot['targets']}"
        fct = f"{tot['fact_hits']}/{tot['fact_total']}"
        print(
            f"{'TOTAL':<6} | {mode:<10} | {tgt:>5} | {fct:>5} | {tot['llm_calls']:>3d} | {tot['tool_calls']:>5d} | "
            f"{tot['prompt_tokens']:>7d} | {tot['cached_tokens']:>7d} | {tot['peak_prompt_tokens']:>7d} | "
            f"{tot['total_tokens']:>7d} | {tot['elapsed_s']:>7.1f}"
        )


COMMANDS: dict[str, Callable] = {
    "completion": _handle_completion,
    "config": _handle_config,
    "docs": _handle_docs,
    "index": _handle_index,
    "stats": _handle_stats,
    "doctor": _handle_doctor,
    "query": _handle_query,
    "find-references": _handle_find_references,
    "find-implementations": _handle_find_implementations,
    "skeleton": _handle_skeleton,
    "ui-strings": _handle_ui_strings,
    "search": _handle_search,
    "analyze": _handle_analyze,
    "benchmark": _handle_benchmark,
    "ltr-train": _handle_ltr_train,
    "compare": _handle_compare,
}


def _dispatch(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    """Point d'entrée de dispatch — conservé patchable par les tests via
    ``iacorrect.cli._dispatch`` ; délègue au registre ``COMMANDS``.
    """
    _warn_db_env_ignored(args)
    handler = COMMANDS.get(args.command)
    if handler is not None:
        handler(parser, args, ws)
