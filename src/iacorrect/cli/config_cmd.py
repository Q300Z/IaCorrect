"""Sous-commande ``config`` : show / init / validate (P2-5).

Extrait de l'ancien ``iacorrect/cli.py`` ; les helpers de source de
configuration (``_read_raw_toml``, ``_collect_iacorrect_env``…) vivent dans
``.support`` et sont ré-importés ici.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

from iacorrect.config import WorkspaceConfig, effective_embedding_model
from iacorrect.inference import PROFILE_KEYS, InferenceRouter

from .errors import CliError
from .support import (
    _apply_cli_overrides,
    _collect_iacorrect_env,
    _explain_config_source,
    _read_raw_toml,
    _resolve_settings,
)


def _cmd_config_show(args: argparse.Namespace, ws: WorkspaceConfig | None) -> None:
    """P2-8 : affiche la configuration résolue et l'origine de chaque valeur.

    Commande d'affichage pure : n'instancie aucun embedder/LLM et ne lance
    jamais le sidecar GPU. Elle sonde une fois le serveur d'embeddings GPU
    (détection P1-4 mémoïsée, timeout court) pour afficher l'identité
    d'embedding *effective* — celle que ``index``/``search`` compareront
    (garde P0-2). L'origine des valeurs suit l'ordre de résolution
    CLI > iacorrect.toml > env > défaut (P1-6) ; les fichiers ``.env``
    comptent comme env (chargés par ``load_dotenv``). ``--json`` produit un
    rapport machine-readable (intégrations/E2E).
    """
    from iacorrect.gpu_sidecar import sidecar_mode

    source, toml_path = _explain_config_source(args)
    raw = _read_raw_toml(toml_path)

    project_name = args.project
    if project_name is None and ws is not None and len(ws.projects) == 1:
        project_name = next(iter(ws.projects))
    if project_name is None:
        projects_in_toml = raw.get("projects") or {}
        if len(projects_in_toml) == 1:
            project_name = next(iter(projects_in_toml))

    try:
        # project_name auto-sélectionné (projet unique) : les valeurs affichées
        # sont celles *effectives* du projet, pas les défauts racine.
        s = _apply_cli_overrides(
            _resolve_settings(
                ws, project_name, args.repo, args.db, args.config,
                profile=getattr(args, "profile", None),
            ),
            args,
        )
    except OSError as exc:
        raise CliError(f"Configuration illisible : {exc}") from exc

    # P3-8 : résolution via la façade InferenceRouter — l'identité d'embedding
    # et la détection GPU auto affichées sont celles que index/search
    # compareront (garde P0-2). Détection mémoïsée (P1-4) : aucun appel
    # réseau supplémentaire.
    router = InferenceRouter(s)
    emb_route = router.embeddings()
    gpu_url = router.gpu_detected_url()

    llm_sec = raw.get("llm") or {}
    emb_sec = raw.get("embeddings") or {}
    mem_sec = raw.get("memory") or {}
    storage_sec = raw.get("storage") or {}
    index_sec = raw.get("index") or {}
    search_sec = raw.get("search") or {}
    analyze_sec = raw.get("analyze") or {}
    query_sec = raw.get("query") or {}
    proj_sec = (raw.get("projects") or {}).get(project_name or "") or {}

    def origin(
        cli_attr: str | tuple[str, ...] | None,
        toml_hit: bool,
        env_vars: tuple[str, ...],
        prof_attr: str | None = None,
    ) -> str:
        attrs = (cli_attr,) if isinstance(cli_attr, str) else tuple(cli_attr or ())
        if any(getattr(args, attr, None) is not None for attr in attrs):
            return "CLI"
        # URL-3 : une valeur posée par le profil actif prime sur le toml.
        if prof_attr and prof_values.get(prof_attr):
            return f"profil {profile_name}"
        if toml_hit:
            return "iacorrect.toml"
        for var in env_vars:
            if os.getenv(var):
                return f"env ({var})"
        return "défaut"

    def shown(value: object) -> str:
        return "—" if value is None else str(value)

    def mask_secret(value: str | None) -> str:
        """Ne jamais rejouer un jeton : préfixe + longueur seulement."""
        if not value:
            return "—"
        return f"{value[:6]}… ({len(value)} caractères, masqué)"

    # URL-3 : profil d'inférence résolu (ou disponible) affiché en tête.
    profile_name = getattr(args, "profile", None)
    available_profiles = sorted(ws.profiles) if ws is not None else []
    profile_value = profile_name or "—"
    if not profile_name and available_profiles:
        profile_value = f"— (disponibles : {', '.join(available_profiles)})"

    # Valeurs posées par le profil actif (pour l'affichage de l'origine).
    _prof = ws.profiles.get(profile_name, {}) if ws is not None and profile_name else {}
    prof_values: dict[str, str] = {
        "llm_base_url": _prof.get("url", ""),
        "summary_llm_base_url": _prof.get("summary_url") or _prof.get("url", ""),
        "llm_model": _prof.get("model", ""),
        "embedding_model": _prof.get("embedding", ""),
        "embedding_url": _prof.get("embedding_url", ""),
        "summary_llm_model": _prof.get("summary_model", ""),
        "llm_api_key": _prof.get("api_key", ""),
        "summary_llm_api_key": _prof.get("summary_api_key") or _prof.get("api_key", ""),
    }

    rows: list[tuple[str, str, str]] = [
        ("Profil d'inférence", profile_value, "CLI" if profile_name else "défaut"),
        (
            "LLM — base URL",
            shown(s.llm_base_url),
            origin(
                ("llm_url", "inference_url"),
                llm_sec.get("base_url") is not None,
                ("IACORRECT_LLM_BASE_URL", "LLM_BASE_URL"),
                prof_attr="llm_base_url",
            ),
        ),
        (
            "LLM — modèle",
            shown(s.llm_model),
            origin(
                "llm_model",
                llm_sec.get("model") is not None,
                ("IACORRECT_LLM_MODEL", "LLM_MODEL"),
                prof_attr="llm_model",
            ),
        ),
        (
            "Résumés LLM — base URL",
            shown(s.summary_llm_base_url),
            origin(
                ("summary_url", "inference_url"),
                llm_sec.get("summary_base_url") is not None,
                (
                    "IACORRECT_SUMMARY_LLM_BASE_URL",
                    "SUMMARY_LLM_BASE_URL",
                    "IACORRECT_LLM_BASE_URL",
                    "LLM_BASE_URL",
                ),
                prof_attr="summary_llm_base_url",
            ),
        ),
        (
            "Résumés LLM — modèle",
            shown(s.summary_llm_model),
            origin(
                "summary_model",
                llm_sec.get("summary_model") is not None,
                ("IACORRECT_SUMMARY_LLM_MODEL", "SUMMARY_LLM_MODEL"),
                prof_attr="summary_llm_model",
            ),
        ),
        (
            "LLM — jeton (api_key)",
            mask_secret(s.llm_api_key),
            origin(
                None,
                llm_sec.get("api_key") is not None,
                ("IACORRECT_LLM_API_KEY", "LLM_API_KEY"),
                prof_attr="llm_api_key",
            ),
        ),
        (
            "Résumés LLM — jeton (api_key)",
            mask_secret(s.summary_llm_api_key),
            origin(
                None,
                llm_sec.get("summary_api_key") is not None,
                (
                    "IACORRECT_SUMMARY_LLM_API_KEY",
                    "SUMMARY_LLM_API_KEY",
                    "IACORRECT_LLM_API_KEY",
                    "LLM_API_KEY",
                ),
                prof_attr="summary_llm_api_key",
            ),
        ),
        (
            "Embeddings — modèle",
            shown(s.embedding_model),
            origin(
                "embedding_model",
                emb_sec.get("model") is not None,
                ("IACORRECT_EMBEDDING_MODEL", "EMBEDDING_MODEL"),
                prof_attr="embedding_model",
            ),
        ),
        (
            "Embeddings — serveur URL",
            shown(s.embedding_url) if s.embedding_url else "(auto-détection / CPU)",
            origin(
                "embedding_url",
                emb_sec.get("base_url") is not None,
                ("IACORRECT_EMBEDDING_URL", "EMBEDDING_URL"),
                prof_attr="embedding_url",
            ),
        ),
        (
            "Embeddings — identité (contrat de l'index)",
            shown(emb_route.identity),
            "dérivée",
        ),
        (
            "Embeddings — détection GPU auto",
            f"détecté : {gpu_url}" if gpu_url else "aucun serveur — embeddings CPU",
            origin(None, False, ("IACORRECT_EMBEDDING_AUTO_URL",)),
        ),
        ("GPU sidecar", sidecar_mode(), origin(None, False, ("IACORRECT_GPU_SIDECAR",))),
        (
            "Indexation — RAM max (MiB)",
            shown(s.max_ram_mb),
            origin("max_ram_mb", mem_sec.get("max_ram_mb") is not None, ("IACORRECT_MAX_RAM_MB",)),
        ),
        (
            "Indexation — RAM libre min (MiB)",
            shown(s.min_free_ram_mb),
            origin(
                "min_free_ram_mb",
                mem_sec.get("min_free_ram_mb") is not None,
                ("IACORRECT_MIN_FREE_RAM_MB",),
            ),
        ),
        (
            "Chemins — dépôt",
            str(s.repo_dir),
            origin("repo", proj_sec.get("path") is not None, ("IACORRECT_REPO_DIR",)),
        ),
        (
            "Chemins — base de données",
            str(s.db_path),
            origin("db", proj_sec.get("db_path") is not None, ("IACORRECT_DB_PATH",)),
        ),
        (
            "Chemins — cache",
            str(s.cache_dir),
            origin(None, storage_sec.get("cache_dir") is not None, ("IACORRECT_CACHE_DIR",)),
        ),
        (
            "Réglages — stockage : lectures immuables (immutable=1)",
            "activé" if s.immutable_reads else "désactivé",
            origin(None, storage_sec.get("immutable_reads") is not None, ()),
        ),
        # --- Réglages persistants (sections toml [index]/[search]/[analyze]/
        # [query]) : la CLI n'a pas de drapeau équivalent ici (commande
        # `config show`), donc l'origine est toml ou défaut.
        (
            "Réglages — index : résumés auto (--summarize)",
            "activé" if s.index_summarize else "désactivé",
            origin(None, index_sec.get("summarize") is not None, ()),
        ),
        (
            "Réglages — index : max résumés",
            shown(s.index_max_summaries),
            origin(None, index_sec.get("max_summaries") is not None, ()),
        ),
        (
            "Réglages — index : messages de commit auto",
            "activé" if s.index_generate_commit_messages else "désactivé",
            origin(None, index_sec.get("generate_commit_messages") is not None, ()),
        ),
        (
            "Réglages — index : max messages de commit",
            shown(s.index_max_commit_messages),
            origin(None, index_sec.get("max_commit_messages") is not None, ()),
        ),
        (
            "Réglages — index : confirmation masquée (-y)",
            "activé" if s.index_assume_yes else "désactivé",
            origin(None, index_sec.get("assume_yes") is not None, ()),
        ),
        (
            "Réglages — index : max fichiers co-change",
            shown(s.max_cochange_files),
            origin(None, index_sec.get("max_cochange_files") is not None, ()),
        ),
        (
            "Réglages — search : mode",
            shown(s.search_mode),
            origin(None, search_sec.get("mode") is not None, ()),
        ),
        (
            "Réglages — search : top",
            shown(s.search_top),
            origin(None, search_sec.get("top") is not None, ()),
        ),
        (
            "Réglages — search : périmètre",
            shown(s.search_scope) if s.search_scope else "(global)",
            origin(None, search_sec.get("scope") is not None, ()),
        ),
        (
            "Réglages — search : min-sim",
            shown(s.search_min_sim) if s.search_min_sim is not None else "(désactivé)",
            origin(None, search_sec.get("min_sim") is not None, ()),
        ),
        (
            "Réglages — search : min-score",
            shown(s.search_min_score) if s.search_min_score is not None else "(désactivé)",
            origin(None, search_sec.get("min_score") is not None, ()),
        ),
        (
            "Réglages — search : max-score",
            shown(s.search_max_score) if s.search_max_score is not None else "(désactivé)",
            origin(None, search_sec.get("max_score") is not None, ()),
        ),
        (
            "Réglages — search : inclure les tests",
            "activé" if s.search_include_tests else "désactivé",
            origin(None, search_sec.get("include_tests") is not None, ()),
        ),
        (
            "Réglages — search : inclure la documentation",
            "activé" if s.search_include_docs else "désactivé",
            origin(None, search_sec.get("include_docs") is not None, ()),
        ),
        (
            "Réglages — search : pas de ré-indexation",
            "activé" if s.search_no_reindex else "désactivé",
            origin(None, search_sec.get("no_reindex") is not None, ()),
        ),
        (
            "Réglages — search : modèle LTR (H4)",
            shown(s.search_ltr_model),
            origin(None, search_sec.get("ltr_model") is not None, ()),
        ),
        (
            "Réglages — analyze : top",
            shown(s.analyze_top),
            origin(None, analyze_sec.get("top") is not None, ()),
        ),
        (
            "Réglages — analyze : max_tool_turns",
            shown(s.analyze_max_tool_turns),
            origin(None, analyze_sec.get("max_tool_turns") is not None, ()),
        ),
        (
            "Réglages — analyze : report_template",
            shown(
                (s.analyze_report_template[:60] + "…")
                if s.analyze_report_template and len(s.analyze_report_template) > 60
                else s.analyze_report_template
            ),
            origin(None, analyze_sec.get("report_template") is not None, ()),
        ),
        (
            "Réglages — analyze : no_code",
            shown(s.analyze_no_code),
            origin(None, analyze_sec.get("no_code") is not None, ()),
        ),
        (
            "Réglages — query : max_rows",
            shown(s.query_max_rows),
            origin(None, query_sec.get("max_rows") is not None, ()),
        ),
    ]
    workspace_names = sorted(ws.projects) if ws is not None else []

    if getattr(args, "json", False):
        payload: dict = {
            "config_source": source,
            "toml_path": str(toml_path) if toml_path else None,
            "toml_found": bool(toml_path and toml_path.is_file()),
            "project": project_name,
            "workspace_projects": workspace_names,
            "env": _collect_iacorrect_env(),
            "fields": [{"name": n, "value": v, "source": o} for n, v, o in rows],
        }
        if args.all_projects and ws is not None and ws.projects:
            resolved = []
            for pname in sorted(ws.projects):
                ps = ws.settings_for_project(pname, respect_db_env=False)
                resolved.append(
                    {
                        "name": pname,
                        "repo_dir": str(ps.repo_dir),
                        "db_path": str(ps.db_path),
                        "embedding_identity": effective_embedding_model(ps),
                    }
                )
            payload["resolved_projects"] = resolved
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    print("Configuration résolue")
    toml_desc = f"{toml_path} — source : {source}" if toml_path else source
    if toml_path is not None and not toml_path.is_file():
        toml_desc += " — fichier introuvable"
    print(f"  iacorrect.toml : {toml_desc}")
    if project_name:
        print(f"  projet         : {project_name}")
    elif len(workspace_names) > 1:
        print(
            f"  projet         : workspace multi-projets ({', '.join(workspace_names)})"
            " — précisez --project NOM"
        )
    width = max(len(n) for n, _, _ in rows)
    for name, value, org in rows:
        print(f"  {name:<{width}} : {value}  [{org}]")
    env_entries = _collect_iacorrect_env()
    print("\nVariables d'environnement IaCorrect définies :")
    if env_entries:
        for entry in env_entries:
            suffix = (
                f"  ⚠ déprécié — migrer vers {entry['migrate_to']}" if entry["legacy"] else ""
            )
            print(f"  {entry['name']}={entry['value']}{suffix}")
    else:
        print("  (aucune — valeurs du iacorrect.toml et par défaut)")
    if args.all_projects and ws is not None and ws.projects:
        print("\nProjets résolus (--all) :")
        for pname in sorted(ws.projects):
            ps = ws.settings_for_project(pname, respect_db_env=False)
            print(
                f"  {pname:<20} {ps.repo_dir}  ->  {ps.db_path}"
                f"  ({effective_embedding_model(ps)})"
            )
    elif len(workspace_names) > 1:
        print("\n  Plusieurs projets dans le workspace : utilisez --project NOM pour le détail.")


_INIT_TOML_TEMPLATE = """\
# Configuration IaCorrect — générée par `iacorrect config init`.
# Documentation : docs/CONFIGURATION.md.
# Priorité de résolution : CLI > ce fichier > variables d'environnement
# IACORRECT_* > défauts.
# Toutes les valeurs par défaut sont écrites explicitement : retirez une clé
# (ou commentez-la) pour suivre les défauts des versions futures.

[llm]
base_url = "http://localhost:11434/v1"   # serveur OpenAI-compatible (Ollama par défaut)
model = "qwen4:32b"                      # modèle d'inférence principal
summary_model = "qwen2.5-coder:7b"       # modèle dédié aux résumés métier
summary_workers = 4                      # parallélisme des résumés
# summary_base_url = "http://localhost:11434/v1"  # serveur résumé (défaut : base_url)
# api_key = "env:IACORRECT_LLM_API_KEY"  # jeton Bearer (endpoints protégés type
# summary_api_key = "env:IACORRECT_SUMMARY_LLM_API_KEY"  # Strata) — indirecte
# env:NOM (lue dans l'environnement / .env) ou valeur brute (non recommandée
# si ce fichier est suivi par git). Masqué par `config show`.
# reasoning_effort = "none"           # P2-9 : effort de raisonnement transmis au
#                                     # champ OpenAI (analyses + résumés ; défaut
#                                     # : omit, zéro rupture). Ex. gemma4:26b.

[embeddings]
model = "jinaai/jina-embeddings-v2-base-code"  # modèle d'embeddings code
# base_url = "http://localhost:8090/v1"  # serveur d'embeddings GPU (auto-détecté sinon)
# base_url = "same"                      # réutilise le serveur [llm] s'il expose /v1/embeddings

# Profils d'inférence nommés, sélectionnables via --profile <nom> :
# [profiles.gpu]
# url = "http://localhost:8090/v1"         # LLM principal + résumés (sauf summary_url explicite)
# model = "qwen4:32b"
# embedding = "jinaai/jina-embeddings-v2-base-code"
# summary_url = "http://localhost:11434/v1"

[storage]
# data_dir est facultatif : par défaut, l'index de chaque projet vit dans
# <projet>/.iacorrect/<nom-du-projet>.db. Un data_dir explicite regroupe
# les index dans un répertoire centralisé (<data_dir>/<nom-du-projet>.db).
# data_dir = "./data"
# cache_dir = "~/.cache/iacorrect"        # cache temporaire (défaut : cache système)
# immutable_reads = false                 # P1.7 : lectures strictement en
#                                         # lecture seule (immutable=1, aucun
#                                         # -wal/-shm) — à activer seulement si
#                                         # l'index est garanti statique ;
#                                         # défaut : mode=ro historique

[memory]
max_ram_percent = 70.0                   # part de RAM visée par les batchs (0..100)
min_free_ram_mb = 1024                   # RAM libre minimale avant de ralentir
embed_batch_size = 16                    # fichiers par batch d'embedding
index_batch_files = 100                  # fichiers par batch d'indexation
# max_ram_mb = 4096                      # plafond absolu (prioritaire sur le %)

[index]
summarize = false                        # résumés métier automatiques
max_summaries = 60                       # borne des résumés par indexation
generate_commit_messages = false         # brouillage des messages de commit vides
max_commit_messages = 100                # borne des brouillages par indexation
assume_yes = false                       # masque la confirmation Ollama parallèle (-y)
max_cochange_files = 15                  # ignore les commits touchant plus de N fichiers
# exclude_dirs = ["vendor", "build"]     # dossiers exclus en plus des défauts
# exclude_patterns = ["*.min.js"]        # motifs glob exclus

[search]
mode = "hybrid_graph"                    # fts | vector | hybrid_rrf | hybrid_graph | intent | hybrid_graph_ltr
top = 10                                 # nombre de résultats
include_tests = false                    # inclure les tests (rôle « test »)
include_docs = false                     # inclure la documentation (rôle « doc »)
no_reindex = true                        # la recherche ne réindexe pas (--reindex force)
# ltr_model = ".iacorrect/ltr.json"      # H4 : modèle LTR (off par défaut ;
                                         # produit par `iacorrect ltr-train`)
# scope = "src/main/java"                # préfixes de dossiers (séparés par virgules)
# min_sim = 0.45                         # seuil de similarité vectorielle minimal (0..1)
# min_score = 0.02                       # score final minimal accepté (échelle selon le mode)
# max_score = 1.0                        # score final maximal accepté (optionnel)

[analyze]
top = 12                                 # fichiers de contexte
max_tool_turns = 3                       # tours d'outils indexés (Pass 2)
# report_template = "rapport.md"         # structure Markdown du rapport final
                                         # (remplace les sections intégrées ; CLI : --report-template)
# no_code = false                        # rapport final sans blocs de code
                                         # (prose uniquement ; CLI : --no-code)

[query]
max_rows = 100                           # lignes max affichées (0 = illimité)

# [docs]                                 # (lot F) documentation externe :
# enabled = false                        # corpus documentaire tout format, lecture seule
# paths = ["~/docs"]                     # répertoires (MD, .rst, projet de code…) fusionnés (RRF)

[projects.{name}]
vcs = "auto"                             # auto | git | svn | none
# path = "."                             # racine du projet indexé (facultatif —
                                         # défaut : le répertoire du toml)
# db_path = "./data/{name}.db"           # index SQLite (défaut : <data_dir>/{name}.db,
                                         # sinon <projet>/.iacorrect/{name}.db)
# depends_on = []                        # projets dépendants (résolution graphe)
# description = ""                       # description libre du projet
"""


def _cmd_config_init(args: argparse.Namespace) -> None:
    """E4 : génère un ``iacorrect.toml`` modèle dans le dépôt cible.

    N'écrase jamais un fichier existant sans ``--force``. Le nom de projet
    vient de ``--name`` ou du nom du répertoire cible, nettoyé pour rester
    une clé TOML valide. Aucune sonde réseau, aucun sidecar.
    """
    target = Path(args.repo).expanduser().resolve() if args.repo else Path.cwd().resolve()
    if not target.is_dir():
        raise CliError(f"Répertoire cible introuvable : {target}")
    toml_path = target / "iacorrect.toml"
    if toml_path.exists() and not args.force:
        raise CliError(
            f"{toml_path} existe déjà — utilisez --force pour l'écraser "
            "(sauvegardez-le d'abord si nécessaire)."
        )
    raw_name = args.name or target.name
    # Clé TOML bare : ASCII alnum + "-" + "_" uniquement (pas d'accents).
    project_name = "".join(
        c if (c.isascii() and c.isalnum()) or c in "-_" else "_" for c in raw_name
    )
    if not project_name or project_name[0].isdigit():
        project_name = f"projet_{project_name}"
    toml_path.write_text(_INIT_TOML_TEMPLATE.format(name=project_name), encoding="utf-8")
    print(f"[IaCorrect] Configuration écrite : {toml_path}")
    print(f'  projet : {project_name} (racine : répertoire du toml — clé « path » facultative)')
    print(f"  Prochaine étape : iacorrect index --repo {target}")


def _cmd_config_validate(args: argparse.Namespace, ws: WorkspaceConfig | None) -> None:
    """E4 : valide la configuration résolue (toml + env) — OK/WARN/FAIL.

    Vérifications statiques uniquement (syntaxe, structure, chemins, types,
    URLs) : aucun embedder instancié, aucun sidecar lancé, aucune sonde
    réseau. Code de sortie : 1 s'il y a au moins un FAIL (comme doctor).
    Un TOML syntaxiquement invalide est rejeté en amont par ``main()``
    (exit 1, message « Configuration TOML invalide »).
    """
    checks: list[dict[str, str]] = []

    def add(section: str, level: str, title: str, detail: str = "", hint: str = "") -> None:
        checks.append(
            {"section": section, "level": level, "title": title, "detail": detail, "hint": hint}
        )

    source, toml_path = _explain_config_source(args)

    # --- 1. Fichier TOML : syntaxe, sections et clés connues -----------------
    known_sections = {"llm", "embeddings", "storage", "memory", "index", "projects", "profiles",
                      "search", "analyze", "query"}
    known_section_keys: dict[str, set[str]] = {
        "llm": {"base_url", "model", "summary_base_url", "summary_model", "summary_workers",
                "api_key", "summary_api_key"},
        "embeddings": {"model", "base_url"},
        "storage": {"data_dir", "cache_dir", "immutable_reads"},
        "memory": {
            "max_ram_mb",
            "max_ram_percent",
            "min_free_ram_mb",
            "embed_batch_size",
            "index_batch_files",
        },
        "index": {
            "exclude_dirs",
            "exclude_patterns",
            "summarize",
            "max_summaries",
            "generate_commit_messages",
            "max_commit_messages",
            "assume_yes",
            "max_cochange_files",
        },
        "search": {"mode", "top", "scope", "min_sim", "min_score", "max_score",
                   "include_tests", "include_docs", "no_reindex", "ltr_model"},
        "analyze": {"top", "max_tool_turns", "report_template", "no_code"},
        "query": {"max_rows"},
    }
    known_project_keys = {"path", "db_path", "vcs", "depends_on", "description"}
    valid_vcs = {"auto", "git", "svn"}

    data: dict | None = None
    if toml_path is not None and toml_path.is_file():
        add("Fichier", "OK", "iacorrect.toml", f"{toml_path} — source : {source}")
        try:
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            add("Fichier", "FAIL", "Lecture/syntaxe TOML", str(exc),
                "Corrigez la syntaxe (sections [x], clés = valeurs).")
        if data is not None:
            if not data:
                add("Fichier", "WARN", "Fichier vide",
                    "Aucune section définie : valeurs par défaut uniquement.",
                    'Déclarez au moins un projet : [projects.NOM]\n  path = "./mon-repo"')
            for section in data:
                if section not in known_sections:
                    add("Structure", "WARN", f"Section inconnue [{section}]", "Elle sera ignorée.",
                        f"Sections connues : {', '.join(sorted(known_sections))}")
            for section, allowed in known_section_keys.items():
                sec = data.get(section)
                if sec is None:
                    continue
                if not isinstance(sec, dict):
                    add("Structure", "FAIL", f"Section [{section}]", "Ce n'est pas une table TOML.")
                    continue
                for key in sec:
                    if key not in allowed:
                        add("Structure", "WARN", f"Clé inconnue [{section}].{key}",
                            "Elle sera ignorée.",
                            f"Clés connues : {', '.join(sorted(allowed))}")
    elif toml_path is not None:
        add("Fichier", "WARN", "iacorrect.toml", f"{source} — fichier introuvable",
            "Vérifiez --config ou IACORRECT_CONFIG.")
    else:
        add("Fichier", "INFO", "iacorrect.toml", f"aucun fichier — {source}")

    # --- 2. Projets : chemins, vcs, clés -------------------------------------
    if data is not None:
        projects = data.get("projects")
        if projects is None:
            add("Projets", "INFO", "Aucun projet déclaré",
                "Valeurs par défaut ; --project échouera.",
                'Exemple : [projects.mon_projet]\n  path = "."')
        elif not isinstance(projects, dict):
            add("Projets", "FAIL", "[projects]", "Ce n'est pas une table TOML.")
        else:
            for pname, pdata in projects.items():
                if not isinstance(pdata, dict):
                    add("Projets", "FAIL", f"Projet '{pname}'", "Ce n'est pas une table TOML.")
                    continue
                for key in pdata:
                    if key not in known_project_keys:
                        add("Projets", "WARN", f"Clé inconnue [projects.{pname}].{key}",
                            "Elle sera ignorée.",
                            f"Clés connues : {', '.join(sorted(known_project_keys))}")
                base_dir = toml_path.parent if toml_path is not None else Path.cwd()
                raw_path = pdata.get("path")
                if raw_path is None:
                    # Convention v3 (2026-12-21) : « path » facultatif —
                    # défaut : le répertoire du toml.
                    proj_path = base_dir.resolve()
                    add("Projets", "OK", f"Projet '{pname}'",
                        f"{proj_path} (path implicite — répertoire du toml)")
                else:
                    raw_p = Path(str(raw_path)).expanduser()
                    proj_path = (
                        raw_p.resolve()
                        if raw_p.is_absolute()
                        else (base_dir / raw_p).resolve()
                    )
                    if not proj_path.is_dir():
                        add("Projets", "FAIL", f"Projet '{pname}'",
                            f"Chemin introuvable : {proj_path}")
                    else:
                        add("Projets", "OK", f"Projet '{pname}'", str(proj_path))
                vcs = str(pdata.get("vcs") or "auto")
                if vcs not in valid_vcs:
                    add("Projets", "FAIL", f"Projet '{pname}'", f"vcs invalide : {vcs!r}",
                        f"Valeurs : {', '.join(sorted(valid_vcs))}")
                # Types numériques du projet (db_path est un chemin, pas un nombre)
                if "db_path" in pdata and not str(pdata["db_path"]).strip():
                    add("Projets", "WARN", f"Projet '{pname}'", "db_path vide.")

    # --- 2b. Profils d'inférence [profiles.<nom>] (URL-3) ----------------------
    if data is not None:
        profiles = data.get("profiles")
        if profiles is not None:
            if not isinstance(profiles, dict):
                add("Profils", "FAIL", "[profiles]", "Ce n'est pas une table TOML.")
            else:
                for pname, pdata in profiles.items():
                    if not isinstance(pdata, dict):
                        add("Profils", "FAIL", f"Profil '{pname}'", "Ce n'est pas une table TOML.")
                        continue
                    for key in pdata:
                        if key not in PROFILE_KEYS:
                            add("Profils", "WARN", f"Clé inconnue [profiles.{pname}].{key}",
                                "Elle sera ignorée.",
                                f"Clés connues : {', '.join(sorted(PROFILE_KEYS))}")
                    for key in ("url", "embedding_url", "summary_url"):
                        value = pdata.get(key)
                        if value is not None and not str(value).startswith(("http://", "https://")):
                            add("Profils", "FAIL", f"[profiles.{pname}].{key}",
                                f"URL invalide : {value!r}",
                                "Attendu : http://hôte:port[/préfixe]")
                    if not pdata:
                        add("Profils", "WARN", f"Profil '{pname}'", "Section vide — sans effet.")

    # --- 3. Environnement : legacy, URLs, workers ----------------------------
    for entry in _collect_iacorrect_env():
        if entry["legacy"]:
            add("Environnement", "WARN", entry["name"],
                f"défini à {entry['value']!r} — nom déprécié (E1).",
                f"Migrez vers {entry['migrate_to']}.")
        elif (
            entry["name"].endswith(("BASE_URL", "_URL"))
            and entry["value"]
            and not entry["value"].startswith(("http://", "https://"))
        ):
            add(
                "Environnement",
                "FAIL",
                entry["name"],
                f"URL invalide : {entry['value']!r}",
                "Attendu : http://hôte:port[/préfixe]",
            )
    workers_env = os.getenv("IACORRECT_SUMMARY_WORKERS") or os.getenv("SUMMARY_WORKERS")
    if workers_env is not None:
        try:
            if int(workers_env) < 1:
                raise ValueError(workers_env)
        except ValueError:
            add("Environnement", "FAIL", "IACORRECT_SUMMARY_WORKERS",
                f"Valeur invalide : {workers_env!r}", "Entier ≥ 1 attendu.")

    # --- 4. Types toml (llm.summary_workers, URLs) ---------------------------
    if data is not None:
        llm_sec = data.get("llm") or {}
        if isinstance(llm_sec, dict):
            workers_toml = llm_sec.get("summary_workers")
            if workers_toml is not None:
                try:
                    if int(workers_toml) < 1:
                        raise ValueError(workers_toml)
                except (TypeError, ValueError):
                    add("Toml", "FAIL", "[llm].summary_workers",
                        f"Valeur invalide : {workers_toml!r}", "Entier ≥ 1 attendu.")
            for key in ("base_url", "summary_base_url"):
                value = llm_sec.get(key)
                if value is not None and not str(value).startswith(("http://", "https://")):
                    add("Toml", "FAIL", f"[llm].{key}", f"URL invalide : {value!r}",
                        "Attendu : http://hôte:port[/préfixe]")
        emb_sec = data.get("embeddings") or {}
        if isinstance(emb_sec, dict):
            value = emb_sec.get("base_url")
            # URL-2 : la valeur spéciale "same" (même serveur d'inférence) est valide.
            if (
                value is not None
                and value != "same"
                and not str(value).startswith(("http://", "https://"))
            ):
                add("Toml", "FAIL", "[embeddings].base_url", f"URL invalide : {value!r}",
                    'Attendu : http://hôte:port[/préfixe] ou "same"')

    # --- 5. Résolution complète (catch-all) ----------------------------------
    try:
        _apply_cli_overrides(
            _resolve_settings(
                ws, args.project, args.repo, args.db, args.config,
                profile=getattr(args, "profile", None),
            ),
            args,
        )
        add("Résolution", "OK", "Configuration résolue", "Settings reconstruits sans erreur.")
    except Exception as exc:  # validate rapporte, il ne casse pas
        add("Résolution", "FAIL", "Configuration illisible", f"{type(exc).__name__} : {exc}")

    # --- Sortie ---------------------------------------------------------------
    fails = sum(1 for c in checks if c["level"] == "FAIL")
    warns = sum(1 for c in checks if c["level"] == "WARN")

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "config_source": source,
                    "toml_path": str(toml_path) if toml_path else None,
                    "checks": checks,
                    "ok": fails == 0,
                    "fails": fails,
                    "warnings": warns,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("Validation de la configuration")
        if toml_path is not None:
            print(f"  iacorrect.toml : {toml_path} — source : {source}")
        for check in checks:
            icon = {"OK": "✓", "WARN": "⚠", "FAIL": "✗", "INFO": "·"}[check["level"]]
            print(f"  {icon} [{check['level']}] {check['section']} — {check['title']}")
            if check["detail"]:
                print(f"      {check['detail']}")
            if check["hint"]:
                print(f"      → {check['hint']}")
        verdict = "ÉCHEC" if fails else ("VALIDE" if not warns else "VALIDE (avertissements)")
        print(f"\nRésultat : {verdict} — {fails} échec(s), {warns} avertissement(s).")

    if fails:
        sys.exit(1)

