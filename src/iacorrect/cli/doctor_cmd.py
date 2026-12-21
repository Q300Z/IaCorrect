"""Sous-commande ``doctor`` : diagnostic complet de l'installation (P2-5).

Extrait de l'ancien ``iacorrect/cli.py`` ; partage les helpers de source de
configuration avec ``.support``.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from iacorrect.config import WorkspaceConfig, effective_embedding_model
from iacorrect.embeddings import probe_embedding_server
from iacorrect.hardware import detect_hardware
from iacorrect.indexer import get_stats
from iacorrect.inference import InferenceRouter

from .errors import CliError
from .support import (
    _apply_cli_overrides,
    _explain_config_source,
    _git_head,
    _open_readonly,
    _resolve_settings,
)


def _cmd_doctor(args: argparse.Namespace, ws: WorkspaceConfig | None) -> None:
    """Diagnose configuration, repository, index coherence and backends.

    The one command that never fails on a broken setup — a broken setup is
    exactly what it reports. Exit code 1 iff at least one FAIL (blocking)
    check; warnings and infos do not affect the exit code. ``--json`` emits a
    machine-readable report (used by integrations/E2E); ``--no-probe`` skips
    every network probe.
    """
    checks: list[dict[str, str]] = []

    def add(section: str, level: str, title: str, detail: str = "", hint: str = "") -> None:
        checks.append(
            {"section": section, "level": level, "title": title, "detail": detail, "hint": hint}
        )

    settings = _apply_cli_overrides(
        _resolve_settings(
            ws, args.project, args.repo, args.db, args.config,
            profile=getattr(args, "profile", None),
        ),
        args,
    )
    repo = settings.repo_dir

    # --- 1. Configuration ---
    source, toml_path = _explain_config_source(args)
    if toml_path is not None and toml_path.is_file():
        add("Configuration", "OK", "iacorrect.toml", f"{toml_path} — source : {source}")
    elif toml_path is not None:
        add(
            "Configuration",
            "WARN",
            "iacorrect.toml",
            f"{source}",
            "Vérifiez le chemin (--config ou IACORRECT_CONFIG).",
        )
    else:
        add("Configuration", "INFO", "iacorrect.toml", f"aucun fichier — {source}")

    if ws is not None:
        names = ", ".join(sorted(ws.projects)) or "(aucun)"
        chosen = args.project or (next(iter(ws.projects)) if len(ws.projects) == 1 else "(premier)")
        add("Configuration", "INFO", "Projet(s)", f"{names} — utilisé : {chosen}")

    # URL-3 : profil d'inférence explicitement demandé.
    profile_name = getattr(args, "profile", None)
    if profile_name:
        add(
            "Configuration",
            "INFO",
            "Profil d'inférence",
            f"{profile_name} — appliqué par-dessus le toml (sous les drapeaux CLI)",
        )

    if repo.is_dir():
        add("Configuration", "OK", "Dépôt cible", str(repo))
        if (repo / ".git").exists():
            add("Configuration", "OK", "Dépôt git", "détecté (.git présent)")
        else:
            add(
                "Configuration",
                "WARN",
                "Dépôt git",
                "absent — l'historique des commits ne sera pas indexé",
                "git init + commit, ou visez un dépôt git.",
            )
    else:
        add(
            "Configuration",
            "FAIL",
            "Dépôt cible",
            f"{repo} introuvable",
            "Corrigez --repo ou la configuration du projet.",
        )

    # --- 2. Index ---
    db = settings.db_path
    stats: dict | None = None
    if db.is_file():
        add("Index", "OK", "Base de données", f"{db} ({db.stat().st_size / 1024:.0f} Ko)")
    else:
        add(
            "Index",
            "FAIL",
            "Base de données",
            f"{db} absent",
            "Construisez l'index : iacorrect index",
        )

    if db.is_file():
        try:
            conn = _open_readonly(settings)
            try:
                stats = get_stats(conn)
            finally:
                conn.close()
        except (CliError, sqlite3.Error, OSError) as exc:
            add(
                "Index",
                "FAIL",
                "Lecture de l'index",
                str(exc),
                "Réindexez si le fichier est corrompu : iacorrect index --full",
            )

    if stats is not None:
        # Cohérence dépôt : l'incident GoodFood (index construit depuis le CWD
        # au lieu du dépôt cible) doit être visible, pas un avertissement noyé.
        stored_root = stats.get("repo_root")
        if stored_root:
            if Path(stored_root).resolve() == repo.resolve():
                add("Index", "OK", "Cohérence dépôt", "l'index a été construit pour ce dépôt")
            else:
                add(
                    "Index",
                    "FAIL",
                    "Cohérence dépôt",
                    f"index construit pour « {stored_root} », cible courante « {repo} »",
                    f"→ iacorrect … --repo {stored_root} (ou réindexez : iacorrect index)",
                )
        else:
            add(
                "Index",
                "INFO",
                "Cohérence dépôt",
                "métadonnée absente (index legacy) — non vérifié",
            )

        # Espace vectoriel : garde P0-2 rendue visible avant que search n'échoue.
        stored_model = stats.get("embedding_model")
        expected_model = effective_embedding_model(settings)
        if stored_model:
            if stored_model == expected_model:
                add("Index", "OK", "Espace vectoriel", f"modèle d'embedding : {stored_model}")
            else:
                add(
                    "Index",
                    "FAIL",
                    "Espace vectoriel",
                    f"index construit avec « {stored_model} », configuration courante « {expected_model} »",
                    "Reconstruisez avec la même configuration : iacorrect index --full "
                    "(ou --force-reembed).",
                )
        else:
            add(
                "Index",
                "INFO",
                "Espace vectoriel",
                "métadonnée absente (index legacy) — non vérifié",
            )

        # Complétude : chaque symbole devrait avoir son vecteur (indexation
        # interrompue = le cas GoodFood à 25 %).
        symbols = int(stats.get("symbols") or 0)
        vectors = int(stats.get("symbol_vectors") or 0)
        if symbols and vectors < symbols:
            add(
                "Index",
                "WARN",
                "Complétude",
                f"{vectors}/{symbols} symboles vectorisés — indexation probablement interrompue",
                "Relancez : iacorrect index",
            )
        elif symbols:
            add("Index", "OK", "Complétude", f"{symbols} symboles, {vectors} vecteurs")

        add(
            "Index",
            "INFO",
            "Statistiques",
            f"{stats.get('files_total', 0)} fichiers, {symbols} symboles, "
            f"{stats.get('commits', 0)} commits, {stats.get('files_summarized', 0)} résumés",
        )

        # Fraîcheur : HEAD vs dernier commit indexé (hors dépôts non-git).
        head = _git_head(repo)
        last = stats.get("last_indexed_commit")
        if head is not None and last:
            if last.startswith(head) or head.startswith(last):
                add("Index", "OK", "Fraîcheur", f"indexé à {head} (HEAD actuel)")
            else:
                add(
                    "Index",
                    "WARN",
                    "Fraîcheur",
                    f"index au commit {str(last)[:12]}, HEAD actuel {head}",
                    "iacorrect index (ré-indexation incrémentale)",
                )

    # --- 3. Matériel (GPU-1) ---
    gpu = detect_hardware()
    if gpu.has_gpu:
        add("Matériel", "OK", "GPU", gpu.describe())
    else:
        add(
            "Matériel",
            "INFO",
            "GPU",
            "aucun GPU détecté — embeddings CPU fastembed",
        )

    # --- 4. Backends ---
    probe = not args.no_probe

    # Embeddings : backend effectivement utilisé + sonde joignabilité.
    # Résolution centralisée dans la façade InferenceRouter (P3-8) :
    # config explicite > détection auto GPU > CPU fastembed.
    router = InferenceRouter(settings)
    emb_route = router.embeddings()
    if emb_route.device == "remote":
        backend_desc = f"serveur distant (config explicite) : {emb_route.url}"
    elif emb_route.device == "gpu":
        backend_desc = f"serveur GPU (détection auto) : {emb_route.url}"
    else:
        backend_desc = f"CPU (fastembed) : {emb_route.model}"
    backend_url = emb_route.url
    if backend_url and probe:
        # Sonde générique OpenAI-compatible (même protocole GET /v1/models que
        # les embeddings — probe_embedding_server ne fait pas d'appel d'embedding).
        if probe_embedding_server(backend_url, api_key=settings.embedding_api_key):
            add("Backends", "OK", "Embeddings", f"{backend_desc} — joignable")
        else:
            if db.is_file():
                add(
                    "Backends",
                    "FAIL",
                    "Embeddings",
                    f"{backend_desc} — INJOIGNABLE (search échouera)",
                    "Démarrez le serveur ou retirez la configuration GPU.",
                )
            else:
                add(
                    "Backends",
                    "WARN",
                    "Embeddings",
                    f"{backend_desc} — INJOIGNABLE (repli CPU possible à l'indexation)",
                )
    elif backend_url:
        add("Backends", "INFO", "Embeddings", f"{backend_desc} — sonde ignorée (--no-probe)")
    else:
        add("Backends", "OK", "Embeddings", backend_desc)
        if probe:
            from iacorrect.gpu_sidecar import sidecar_runtime

            runtime = sidecar_runtime()
            if runtime and gpu.has_gpu:
                add(
                    "Backends",
                    "INFO",
                    "Sidecar GPU",
                    f"Runtime {runtime} détecté : le sidecar GPU sera lancé automatiquement "
                    "au prochain index/search (IACORRECT_GPU_SIDECAR=off pour désactiver).",
                )

    # LLM : pures dépendances optionnelles (analyze, --summarize) → jamais FAIL.
    for label, route, api_key in (
        ("LLM principal", router.llm(), settings.llm_api_key),
        ("LLM résumés", router.summary_llm(), settings.summary_llm_api_key),
    ):
        url = route.url or ""
        if not probe:
            add("Backends", "INFO", label, f"{url} — sonde ignorée (--no-probe)")
            continue
        if probe_embedding_server(url, api_key=api_key):
            add("Backends", "OK", label, f"{url} — joignable")
        else:
            add(
                "Backends",
                "WARN",
                label,
                f"{url} — INJOIGNABLE (analyze / --summarize indisponibles)",
                "Vérifiez le serveur (Ollama, llama-server) ou IACORRECT_LLM_BASE_URL / "
                "IACORRECT_SUMMARY_LLM_BASE_URL.",
            )

    # --- 5. Environnement ---
    add(
        "Environnement",
        "INFO",
        "Python",
        f"{sys.version.split()[0]} — SQLite {sqlite3.sqlite_version}",
    )

    # --- Sortie ---
    n_fail = sum(1 for c in checks if c["level"] == "FAIL")
    n_warn = sum(1 for c in checks if c["level"] == "WARN")
    n_ok = sum(1 for c in checks if c["level"] == "OK")

    if args.json:
        print(
            json.dumps(
                {
                    "checks": checks,
                    "summary": {"fail": n_fail, "warn": n_warn, "ok": n_ok},
                    "exit_code": 1 if n_fail else 0,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print("iacorrect doctor — diagnostic")
        marks = {"OK": "[ OK ]", "WARN": "[WARN]", "FAIL": "[FAIL]", "INFO": "[  i ]"}
        current_section: str | None = None
        for c in checks:
            if c["section"] != current_section:
                current_section = c["section"]
                print(f"\n{current_section}")
            print(f"  {marks[c['level']]} {c['title']} : {c['detail']}")
            if c["hint"]:
                print(f"         ↳ {c['hint']}")
        print()
        verdict = "Prêt." if n_fail == 0 else "Des actions correctives sont requises."
        print(f"Bilan : {n_fail} échec(s), {n_warn} avertissement(s) — {verdict}")

    if n_fail:
        sys.exit(1)

