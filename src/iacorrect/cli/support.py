"""Support partagé de la CLI : signaux, gardes, settings, pertinence, sources config.

P2-5 : extrait de l'ancien ``iacorrect/cli.py`` monolithique ; aucun effet de
bord à l'import. Les symboles monkeypatchés par les tests sur le paquet
(``_require_index``) sont résolus via ``iacorrect.cli`` au moment de l'appel.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

import iacorrect.cli as pkg
from iacorrect.config import Settings, WorkspaceConfig, effective_embedding_model
from iacorrect.db import connect
from iacorrect.index_lock import IndexRunBusyError, IndexRunLock
from iacorrect.indexer import index_repository
from iacorrect.inference import InferenceRouter, apply_profile_values
from iacorrect.memory_guard import MemoryGuard, MemoryLimitExceeded
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import RetrievalHit

from ._stdio import _force_utf8_stdio  # noqa: F401  (réexport : surface publique inchangée)
from .errors import CliError, IndexMissingError, ShutdownRequested


def _install_signal_handlers() -> None:
    """Turn SIGTERM into a clean ShutdownRequested so main() can exit gracefully.

    SIGINT (Ctrl+C) already raises KeyboardInterrupt, handled in main().
    """
    if threading.current_thread() is not threading.main_thread():
        return  # signal.signal only works in the main thread

    def _on_term(_signum: int, _frame: object) -> None:
        raise ShutdownRequested("SIGTERM reçu — arrêt demandé")

    with contextlib.suppress(ValueError, OSError):  # platform without SIGTERM
        signal.signal(signal.SIGTERM, _on_term)


def _suggest_existing_indexes(s: Settings) -> str:
    """List existing *.db indexes near the target so a missing index is not a dead end.

    Looks next to the target DB, in ``<repo>/.iacorrect`` and in the current
    directory. Each candidate shows its size and, when readable, the repository
    it was indexed for.
    """
    dirs: list[Path] = []
    seen: set[Path] = set()
    for candidate in (s.db_path.parent, s.repo_dir / ".iacorrect", Path.cwd() / ".iacorrect"):
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        dirs.append(resolved)

    entries: list[str] = []
    total = 0
    for directory in dirs:
        try:
            candidates = sorted(
                directory.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True
            )
        except OSError:
            continue
        for db_file in candidates:
            total += 1
            if len(entries) >= 8:
                continue
            try:
                size_mb = db_file.stat().st_size / (1024 * 1024)
            except OSError:
                size_mb = 0.0
            repo_hint = ""
            try:
                conn = connect(db_file, read_only=True)
                try:
                    row = conn.execute("SELECT value FROM meta WHERE key = 'repo_root'").fetchone()
                finally:
                    conn.close()
                if row is not None:
                    repo_hint = f" → dépôt : {row[0]}"
            except (sqlite3.Error, OSError):
                pass  # not a readable index: still list it, it may need --full
            entries.append(f"    • {db_file} ({size_mb:.1f} Mo){repo_hint}")

    if not total:
        return ""
    hidden = total - len(entries)
    more = f"    … et {hidden} autre(s) base(s).\n" if hidden > 0 else ""
    return (
        f"  Index existants trouvés ({total}) :\n"
        + "\n".join(entries)
        + "\n"
        + more
        + "  Ciblez-en un avec --db <chemin> (ou --project s'il est déclaré dans le toml)."
    )


def _require_index(s: Settings) -> None:
    """Fail fast with an explicit, actionable message when the target index is missing."""
    if not s.db_path.is_file():
        suggestions = _suggest_existing_indexes(s)
        discovery = f"{suggestions}\n" if suggestions else ""
        raise IndexMissingError(
            f"Index introuvable : {s.db_path}\n"
            + discovery
            + "  Sinon, lancez l'indexation avant cette commande :\n"
            "    iacorrect index          (incrémentale)\n"
            "    iacorrect index --full   (complète)\n"
            "  Options --repo / --db / --config selon votre cible."
        )


def _open_readonly(s: Settings) -> sqlite3.Connection:
    """Open the index read-only, with a clear error if it does not exist."""
    pkg._require_index(s)
    return connect(s.db_path, read_only=True, immutable=s.immutable_reads)


def _warn_index_repo_mismatch(s: Settings) -> None:
    """Warn when the index was built for a different repository than the current target.

    Guards against the silent wrong-index trap: an index accidentally built in one
    directory (e.g. the home directory) would otherwise serve results for every
    project queried against it. Indexes without the `repo_root` meta key (built
    before this check existed) are not verified — backward compatibility.
    """
    if not s.db_path.is_file():
        return
    try:
        conn = connect(s.db_path, read_only=True)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'repo_root'").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return
    if row is None:
        return  # legacy index without repo_root meta: nothing to compare
    stored = Path(row[0]).resolve()
    target = Path(s.repo_dir).resolve()
    if stored != target:
        print(
            f"[IaCorrect] ⚠ Index incohérent : construit pour « {stored} », "
            f"cible courante « {target} ».\n"
            "  Les résultats risquent de venir d'un autre dépôt.\n"
            f"  → Pour utiliser l'index existant, ajoutez : --repo {stored}\n"
            f"  → Ou réindexez la cible courante : iacorrect index --repo {target}",
            file=sys.stderr,
        )


def _assert_index_embedding_matches(s: Settings) -> None:
    """Fail fast when the index was built with a different embedding model/server.

    The vector dimension is enforced by sqlite-vec at query time, but two
    different models can share the same dimension (e.g. jina and nomic are both
    768-dim) and would silently return meaningless cross-space results. The
    index metadata records the effective identity (see
    :func:`~iacorrect.config.effective_embedding_model`).
    """
    if not s.db_path.is_file():
        return
    try:
        conn = connect(s.db_path, read_only=True)
        try:
            meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
        finally:
            conn.close()
    except sqlite3.Error:
        return  # unreadable meta: the indexer guard will handle it on next write
    prev_model = meta.get("embedding_model")
    expected = effective_embedding_model(s)
    if prev_model and prev_model != expected:
        raise CliError(
            f"Index construit avec un autre modèle d'embedding ({prev_model}) "
            f"que celui actuellement configuré ({expected}).\n"
            "  Les vecteurs seraient comparés entre deux espaces différents.\n"
            "  → Reconstruisez avec la même configuration d'embedding "
            "(IACORRECT_EMBEDDING_URL / --embedding-url / --embedding-model) :\n"
            "    iacorrect index --full (ou --force-reembed)."
        )


def _refresh_index_before_search(
    s: Settings, embedder: EmbedderProtocol, guard: MemoryGuard
) -> None:
    """Incrementally re-index the target repo so ``search`` reflects on-disk state.

    Best-effort freshness gate run by ``search`` before retrieving: only
    changed/added/deleted files are reprocessed (unchanged ones keep their
    embeddings, so a clean run is cheap). Operational failures are reported on
    stderr but never block the search — the downstream staleness marking then
    flags results whose spans may be outdated.
    """
    try:
        with IndexRunLock(repo_hint=str(s.repo_dir)):
            res = index_repository(
                s, full=False, summarize=False, embedder=embedder, memory_guard=guard
            )
    except IndexRunBusyError:
        print(
            "[IaCorrect] ⚠ Une indexation est déjà en cours sur cette machine : "
            "rafraîchissement auto de l'index ignoré.\n"
            "  Les résultats peuvent être désynchronisés ; un hit marqué « désync » a un "
            "span de lignes potentiellement obsolète.",
            file=sys.stderr,
        )
        return
    except (sqlite3.Error, OSError, MemoryLimitExceeded) as exc:
        print(
            f"[IaCorrect] ⚠ Ré-indexation avant recherche échouée ({exc}).\n"
            "  Les résultats peuvent être désynchronisés ; un hit marqué « désync » a un "
            "span de lignes potentiellement obsolète.",
            file=sys.stderr,
        )
        return
    upserted = res.get("upserted_files", 0)
    deleted = res.get("deleted_files", 0)
    if upserted or deleted:
        print(
            f"[IaCorrect] Index rafraîchi avant recherche : {upserted} fichier(s) mis à jour, "
            f"{deleted} supprimé(s).",
            file=sys.stderr,
        )

def _validate_target_paths(args: argparse.Namespace) -> None:
    """Check that user-provided paths exist, before any heavy work."""
    if getattr(args, "command", None) in ("doctor", "config"):
        # Doctor et config diagnostiquent/affichent les chemins cassés au lieu de
        # les rejeter : la configuration résolue est précisément ce qu'ils rapportent.
        return
    config = getattr(args, "config", None)
    if config is not None and not config.is_file():
        raise CliError(
            f"Fichier de configuration introuvable : {config}\n"
            "  Attendu : un fichier TOML (ex. : iacorrect.toml). Vérifiez --config."
        )
    repo = getattr(args, "repo", None)
    if repo is not None and not repo.is_dir():
        raise CliError(
            f"Répertoire de dépôt introuvable : {repo}\n"
            "  Attendu : un dossier local existant (ex. : --repo ~/mon-projet)."
        )
    db = getattr(args, "db", None)
    if db is not None:
        parent = db.parent if str(db.parent) else Path(".")
        if not parent.is_dir():
            raise CliError(
                f"Répertoire du fichier index introuvable : {parent}\n"
                "  Créez-le ou vérifiez --db (ex. : --db .iacorrect/mon-projet.db)."
            )


def _load_workspace(
    config_path: Path | None, need_ws: bool, repo: Path | None = None
) -> WorkspaceConfig | None:
    if config_path is not None:
        return WorkspaceConfig.from_toml(config_path)
    # Le toml vivant à côté du dépôt cible (--repo) prime sur celui du CWD :
    # permet de cibler un autre projet sans restart ni flag --config.
    candidates: list[Path] = []
    if repo is not None:
        candidates.append(repo / "iacorrect.toml")
    candidates.append(Path.cwd() / "iacorrect.toml")
    if need_ws:
        for toml in candidates:
            if toml.is_file():
                return WorkspaceConfig.from_toml(toml)
    return None


def _resolve_settings(
    ws: WorkspaceConfig | None,
    project: str | None,
    repo: Path | None,
    db: Path | None,
    config_path: Path | None = None,
    profile: str | None = None,
) -> Settings:
    if ws is not None and project is not None:
        try:
            settings = ws.settings_for_project(project)
        except ValueError:
            available = ", ".join(sorted(ws.projects)) or "(aucun projet défini)"
            raise CliError(
                f"Projet inconnu : '{project}'.\n"
                f"  Projets disponibles : {available}\n"
                "  Vérifiez [projects.*] dans iacorrect.toml (ou utilisez --all)."
            ) from None
    else:
        # --config passé en toml_path : priorité n°1 de l'ordre de résolution
        # (P0-1 : --config > IACORRECT_CONFIG > <repo>/iacorrect.toml > CWD).
        # Sans lui, « --config foo.toml » sans --project résolvait silencieusement
        # un autre toml (IACORRECT_CONFIG / repo_hint / CWD).
        # repo_hint : un iacorrect.toml à côté du dépôt cible (--repo) est
        # chargé même quand le CWD pointe ailleurs (plugin OpenCode, CI…).
        settings = Settings.from_toml(toml_path=config_path, repo_hint=repo)
    if profile is not None:
        # URL-3 : le profil nommé s'applique au-dessus du toml, sous les
        # drapeaux CLI explicites (appliqués ensuite par _apply_cli_overrides).
        _apply_profile(settings, ws, profile)
    if repo is not None:
        settings.repo_dir = repo.expanduser().resolve()
    if db is not None:
        settings.db_path = db.expanduser().resolve()
        # Source explicite (--db) : la convention de nommage (migration
        # index.db → <projet>.db) ne s'y applique pas.
        settings.db_path_explicit = True
    return settings


def _apply_profile(s: Settings, ws: WorkspaceConfig | None, profile: str) -> None:
    """URL-3 : applique un profil d'inférence nommé ``[profiles.<nom>]``.

    Priorité globale : drapeaux CLI explicites > profil > iacorrect.toml >
    env > défaut. Les drapeaux CLI étant appliqués après (via
    ``_apply_cli_overrides``), le profil ne fait ici que remonter au-dessus
    des valeurs du toml. ``url`` pose le LLM principal ET les résumés
    (sauf ``summary_url`` explicite), comme ``--inference-url`` (URL-1).

    Le mapping des clés du profil vers les champs de ``Settings`` est délégué
    à :func:`iacorrect.inference.apply_profile_values` (P3-8, source de
    vérité unique) ; cette fonction ne gère que la recherche du profil et le
    rapport d'erreur CLI.
    """
    if ws is None or profile not in ws.profiles:
        available = ", ".join(sorted(ws.profiles)) if ws is not None else ""
        raise CliError(
            f"Profil inconnu : '{profile}'.\n"
            + (f"  Profils disponibles : {available}\n" if available else "")
            + "  Vérifiez [profiles.*] dans iacorrect.toml."
        )
    apply_profile_values(s, ws.profiles[profile])


def _ensure_default_toml(settings: Settings) -> Path | None:
    """Create a portable starter iacorrect.toml in repo_dir only when CWD == repo_dir."""
    if settings.project_root.resolve() != settings.repo_dir.resolve():
        return None
    toml_path = settings.repo_dir / "iacorrect.toml"
    if toml_path.exists():
        return None
    proj_name = settings.repo_dir.name or "default"
    emb_url_line = f'base_url = "{settings.embedding_url}"\n' if settings.embedding_url else ""
    content = (
        f"[llm]\n"
        f'base_url = "{settings.llm_base_url}"\n'
        f'model = "{settings.llm_model}"\n'
        f'summary_model = "{settings.summary_llm_model}"\n'
        f"summary_workers = {settings.summary_workers}\n\n"
        f"[embeddings]\n"
        f'model = "{settings.embedding_model}"\n'
        f"{emb_url_line}"
        f"\n"
        f"[memory]\n"
        f"max_ram_percent = {settings.max_ram_percent}\n"
        f"min_free_ram_mb = {settings.min_free_ram_mb}\n"
        f"embed_batch_size = {settings.embed_batch_size}\n"
        f"index_batch_files = {settings.index_batch_files}\n\n"
        f"[index]\n"
        f"# Dossiers et motifs supplémentaires à exclure lors de l'indexation\n"
        f"exclude_dirs = []\n"
        f"exclude_patterns = []\n"
        f"# Réglages persistants (priorité : CLI > ce fichier > défaut) :\n"
        f"# summarize = false\n"
        f"# max_summaries = 60\n"
        f"# generate_commit_messages = false\n"
        f"# max_commit_messages = 100\n"
        f"# assume_yes = false\n"
        f"# max_cochange_files = 15\n\n"
        f"[search]\n"
        f"# mode = \"hybrid_graph\"  # fts | vector | hybrid_rrf | hybrid_graph | intent\n"
        f"# top = 10\n"
        f"# scope = \"src/main/java\"\n"
        f"# min_sim = 0.45\n"
        f"# include_tests = false\n"
        f"# include_docs = false\n"
        f"# no_reindex = true\n\n"
        f"[analyze]\n"
        f"# top = 12\n"
        f"# max_tool_turns = 3\n\n"
        f"[query]\n"
        f"# max_rows = 100\n\n"
        f"[projects.{proj_name}]\n"
        f"# db_path omis → convention : .iacorrect/{proj_name}.db\n"
        f"# path omis → défaut : le répertoire du toml (ici « . »)\n"
        f'vcs = "auto"\n'
    )
    toml_path.write_text(content, encoding="utf-8")
    return toml_path


def _apply_memory_overrides(s: Settings, args: argparse.Namespace) -> Settings:
    if getattr(args, "max_ram_mb", None) is not None:
        s.max_ram_mb = max(64, int(args.max_ram_mb))
    if getattr(args, "min_free_ram_mb", None) is not None:
        s.min_free_ram_mb = max(0, int(args.min_free_ram_mb))
    return s


def _warn_deprecated_flag(flag: str, replacement: str) -> None:
    """URL-1 : avertit (stderr) qu'un alias déprécié a été utilisé.

    Zéro rupture : le drapeau déprécié reste pleinement fonctionnel, on
    oriente simplement vers son remplaçant unifié.
    """
    print(
        f"[IaCorrect] Avertissement : {flag} est déprécié ; utilisez {replacement} "
        "(ou la section correspondante dans iacorrect.toml).",
        file=sys.stderr,
    )


def _apply_cli_overrides(s: Settings, args: argparse.Namespace) -> Settings:
    """Apply CLI overrides on top of resolved settings — single resolution point (P1-6).

    Historically only ``index`` applied the inference flags, so
    ``search --embedding-url`` (accepted by the shared parser) was silently
    ignored. Every command that resolves settings now goes through this
    function: resolution order is CLI flags > iacorrect.toml > env vars >
    defaults. Flags belonging to another subparser are absent from ``args``
    (getattr guards), e.g. ``--summary-url`` on ``search``.
    """
    # URL-1 : drapeau unifié posant LLM principal + résumés d'un coup ;
    # --llm-url / --summary-url restent des alias dépréciés (zéro rupture)
    # et priment s'ils sont passés explicitement (plus spécifiques).
    if getattr(args, "inference_url", None):
        s.llm_base_url = args.inference_url
        s.summary_llm_base_url = args.inference_url
    if getattr(args, "llm_url", None):
        _warn_deprecated_flag("--llm-url", "--inference-url")
        s.llm_base_url = args.llm_url
    if getattr(args, "llm_model", None):
        s.llm_model = args.llm_model
    if getattr(args, "embedding_model", None):
        s.embedding_model = args.embedding_model
    if getattr(args, "embedding_url", None):
        s.embedding_url = args.embedding_url
    if getattr(args, "summary_url", None):
        _warn_deprecated_flag("--summary-url", "--inference-url")
        s.summary_llm_base_url = args.summary_url
    if getattr(args, "summary_model", None):
        s.summary_llm_model = args.summary_model
    if getattr(args, "workers", None) is not None:
        s.summary_workers = max(1, args.workers)
    if getattr(args, "max_cochange_files", None) is not None:
        s.max_cochange_files = max(2, args.max_cochange_files)
    # H4 : modèle LTR optionnel (`--ltr` / `[search].ltr_model`) ; vide = off.
    if getattr(args, "ltr", None):
        s.search_ltr_model = args.ltr
    # --- Réglages persistants : les drapeaux CLI priment sur le toml
    # (sections [index]/[search]/[analyze]/[query]) ; les valeurs non posées
    # valent None côté parser, donc les valeurs toml/Settings sont préservées.
    if getattr(args, "summarize", None) is not None:
        s.index_summarize = args.summarize
        if args.summarize:
            # Ombrelle « --summarize couvre tout » : le drapeau active toutes
            # les phases LLM optionnelles de l'index (résumés de fichiers +
            # messages de commit LLM). Le contrôle fin reste dans le toml
            # ([index].summarize / [index].generate_commit_messages), qui
            # conserve leur sens unitaire.
            s.index_generate_commit_messages = True
    if getattr(args, "max_summaries", None) is not None:
        s.index_max_summaries = args.max_summaries
    if getattr(args, "generate_commit_messages", None) is not None:
        s.index_generate_commit_messages = args.generate_commit_messages
    if getattr(args, "max_commit_messages", None) is not None:
        s.index_max_commit_messages = args.max_commit_messages
    if getattr(args, "yes", None) is not None:
        s.index_assume_yes = args.yes
    return _apply_memory_overrides(s, args)


def _apply_search_overrides(s: Settings, args: argparse.Namespace) -> Settings:
    """Applique les drapeaux de ``search`` ayant un équivalent toml ([search]).

    Appelé après ``_apply_cli_overrides`` dans le handler search : chaque
    valeur explicite du CLI prime sur la valeur toml/Settings (priorité
    CLI > toml > défaut) ; ``None`` (drapeau absent) préserve la valeur
    résolue depuis le toml.
    """
    if getattr(args, "mode", None) is not None:
        s.search_mode = args.mode
    if getattr(args, "top", None) is not None:
        s.search_top = args.top
    if getattr(args, "scope", None) is not None:
        s.search_scope = args.scope
    if getattr(args, "min_sim", None) is not None:
        s.search_min_sim = args.min_sim
    if getattr(args, "min_score", None) is not None:
        s.search_min_score = args.min_score
    if getattr(args, "max_score", None) is not None:
        s.search_max_score = args.max_score
    if getattr(args, "include_tests", None) is not None:
        s.search_include_tests = args.include_tests
    if getattr(args, "include_docs", None) is not None:
        s.search_include_docs = args.include_docs
    if getattr(args, "all_roles", None):
        # --all-roles ≡ --include-tests --include-docs (prime sur les deux).
        s.search_include_tests = True
        s.search_include_docs = True
    if getattr(args, "no_reindex", None) is not None:
        s.search_no_reindex = args.no_reindex
    if getattr(args, "reindex", None):
        # --reindex force une ponctuelle : prime sur --no-reindex et sur le toml.
        s.search_no_reindex = False
    return s


def _apply_analyze_overrides(s: Settings, args: argparse.Namespace) -> Settings:
    """Applique les drapeaux de ``analyze`` ayant un équivalent toml ([analyze]).

    Même contrat que ``_apply_search_overrides`` (CLI > toml > défaut).
    """
    if getattr(args, "top", None) is not None:
        s.analyze_top = args.top
    if getattr(args, "max_tool_turns", None) is not None:
        s.analyze_max_tool_turns = args.max_tool_turns
    report_template_arg = getattr(args, "report_template", None)
    if report_template_arg is not None:
        tpl_path = Path(report_template_arg)
        if not tpl_path.is_file():
            raise CliError(f"Template de rapport introuvable : {report_template_arg}")
        s.analyze_report_template = tpl_path.read_text(encoding="utf-8")
    if getattr(args, "no_code", None):
        s.analyze_no_code = True
    return s


def _embeddings_backend_status(s: Settings) -> str:
    """GPU-1 : description une ligne du backend embeddings réellement utilisé.

    Résolution déléguée à :class:`iacorrect.inference.InferenceRouter` (P3-8)
    — même ordre que le sidecar et ``doctor`` : config explicite > détection
    auto GPU > CPU fastembed. Affichée par ``index`` au démarrage (stderr,
    sans polluer le JSON de sortie).
    """
    return InferenceRouter(s).backend_status()


def _maybe_start_gpu_sidecar(s: Settings) -> None:
    """P1-7 : lance le sidecar GPU d'embeddings si aucun serveur n'est joignable.

    Délégué à :meth:`iacorrect.inference.InferenceRouter.ensure_sidecar`
    (P3-8). No-op si une URL d'embeddings est configurée explicitement, si le
    mode ``IACORRECT_GPU_SIDECAR=off`` est actif, ou si le conteneur tourne
    déjà. Jamais bloquant : un échec de lancement retombe silencieusement sur
    CPU. Appelée avant toute résolution d'identité vectorielle (P0-2) pour
    que la détection (P1-4) voie le serveur fraîchement lancé.
    """
    InferenceRouter(s).ensure_sidecar()


def _confirm_summarize_parallel(model: str, base_url: str, workers: int) -> bool:
    """Prompt user to confirm LLM setup before running the --summarize umbrella."""
    print(
        "\n[IaCorrect] Phases LLM (--summarize, ombrelle) : résumés de fichiers "
        "+ messages de commit\n"
        f"  • Modèle cible : {model}\n"
        f"  • Endpoint     : {base_url}\n"
        f"  • Parallélisme : {workers} worker(s)\n"
        "\n"
        "Avant de continuer, assurez-vous que votre serveur LLM (Ollama ou compatible OpenAI)\n"
        "est joignable et configuré pour la parallélisation. Exemple (Ollama) :\n"
        f"  OLLAMA_NUM_PARALLEL={workers} ollama serve\n"
        f"  ollama pull {model}\n",
        file=sys.stderr,
    )
    try:
        answer = input("Confirmer et lancer les phases LLM (résumés + commits) ? [y/N] ").strip().lower()
    except EOFError:
        return False
    return answer in ("y", "yes", "o", "oui")


def _interrupt_hint(command: str | None) -> str:
    """Extra advice appended to interruption messages (resume story for index)."""
    if command == "index":
        return (
            "  L'indexation est transactionnelle et incrémentale : aucune corruption.\n"
            "  Relancez `iacorrect index` pour reprendre là où vous vous êtes arrêté."
        )
    return ""


# Cosine similarity below which a vector-only hit is weak evidence. Calibrated on the
# iacorrect index (jina-embeddings-v2-base-code): junk queries top out around 0.30-0.40,
# while genuine semantic matches (no lexical overlap) score >= 0.50. Hits with FTS
# evidence are never considered weak regardless of similarity.
_LOW_RELEVANCE_SIM = 0.45


def _is_low_relevance(hit: RetrievalHit, threshold: float) -> bool:
    """A hit with no lexical (FTS) evidence and weak or absent vector similarity."""
    if any(src.startswith("fts") for src in hit.sources):
        return False
    return hit.vector_similarity is None or hit.vector_similarity < threshold


# Query terms signalling the user is after tests / docs rather than code.
_TEST_QUERY_TERMS = frozenset({"test", "tests", "testing", "junit", "spec", "specs"})
_DOC_QUERY_TERMS = frozenset({"doc", "docs", "documentation", "readme", "guide", "manual", "wiki"})


def _path_role_hint(path: str) -> str | None:
    """Cheap role guess from a file path; used only to decide whether to print a hint."""
    low = path.lower()
    name = low.rsplit("/", 1)[-1]
    if low.endswith((".md", ".rst", ".adoc", ".txt")) or "/docs/" in low or low.startswith("docs/"):
        return "doc"
    if low.endswith((".properties", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf")):
        return "config"
    if (
        "/test/" in low
        or "/tests/" in low
        or "/spec/" in low
        or name.startswith("test_")
        or name.endswith(("_test.py", "test.java", "tests.java", ".test.js", ".spec.js"))
        or name.startswith("test")
    ):
        return "test"
    return None


def _maybe_hint_widen_roles(query: str, hits: list[RetrievalHit]) -> None:
    """Suggest the matching --include-* flag when the query targets tests/docs but every hit is code."""
    tokens = set(query.lower().replace("_", " ").replace("'", " ").split())
    wants_test = bool(tokens & _TEST_QUERY_TERMS)
    wants_doc = bool(tokens & _DOC_QUERY_TERMS)
    if not (wants_test or wants_doc):
        return
    roles = {_path_role_hint(h.file_path) for h in hits}
    if wants_test and "test" in roles:
        wants_test = False
    if wants_doc and "doc" in roles:
        wants_doc = False
    if not (wants_test or wants_doc):
        return
    flags = [
        flag
        for flag, needed in (
            ("--include-tests", wants_test),
            ("--include-docs", wants_doc),
        )
        if needed
    ]
    print(
        "[IaCorrect] La requête cible des tests/docs alors que les résultats sont du code.\n"
        f"  Relancez avec {' et '.join(flags)} pour élargir la recherche à ces rôles.",
        file=sys.stderr,
    )

def _explain_config_source(args: argparse.Namespace) -> tuple[str, Path | None]:
    """Report which iacorrect.toml wins, mirroring Settings.from_toml's order.

    Returns ``(source_description, path_or_None)`` where the description names
    the resolution source (``--config`` > ``IACORRECT_CONFIG`` > toml next to
    ``--repo`` > CWD). Used by ``doctor`` to make the GoodFood failure mode
    (toml silently not found → wrong embedding identity) visible.
    """
    if args.config is not None:
        return "--config (CLI)", args.config
    env_cfg = os.getenv("IACORRECT_CONFIG")
    if env_cfg:
        path = Path(env_cfg)
        if path.is_file():
            return "IACORRECT_CONFIG (variable d'environnement)", path
        return f"IACORRECT_CONFIG (variable d'environnement) — fichier introuvable : {path}", path
    if args.repo is not None and (args.repo / "iacorrect.toml").is_file():
        return "--repo (toml à côté du dépôt cible)", args.repo / "iacorrect.toml"
    cwd_toml = Path.cwd() / "iacorrect.toml"
    if cwd_toml.is_file():
        return "répertoire courant (CWD)", cwd_toml
    return "aucun — valeurs par défaut et variables d'environnement", None


def _git_head(repo_dir: Path) -> str | None:
    """Short HEAD commit sha, or None when not a git checkout / git unavailable."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _read_raw_toml(toml_path: Path | None) -> dict:
    """Données TOML brutes du fichier résolu (``{}`` si absent ou illisible)."""
    if toml_path is None or not toml_path.is_file():
        return {}
    try:
        return tomllib.loads(toml_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


# E1 : anciens noms sans préfixe encore acceptés (warning de dépréciation) →
# nom préfixé vers lequel migrer. Utilisé par `config show` / `config validate`.
_LEGACY_ENV_MAP: dict[str, str] = {
    "LLM_BASE_URL": "IACORRECT_LLM_BASE_URL",
    "LLM_MODEL": "IACORRECT_LLM_MODEL",
    "SUMMARY_LLM_BASE_URL": "IACORRECT_SUMMARY_LLM_BASE_URL",
    "SUMMARY_LLM_MODEL": "IACORRECT_SUMMARY_LLM_MODEL",
    "SUMMARY_WORKERS": "IACORRECT_SUMMARY_WORKERS",
    "EMBEDDING_MODEL": "IACORRECT_EMBEDDING_MODEL",
    "EMBEDDING_URL": "IACORRECT_EMBEDDING_URL",
}


def _collect_iacorrect_env() -> list[dict]:
    """Variables d'environnement IaCorrect définies dans le processus (E4).

    Les fichiers ``.env`` comptent comme env (chargés par ``load_dotenv``).
    Les anciens noms sans préfixe sont marqués ``legacy`` avec la cible de
    migration ; les variables préfixées ``IACORRECT_*`` sont listées telles
    quelles (audit complet de l'environnement IaCorrect).
    """
    entries: list[dict] = []
    for name in sorted(_LEGACY_ENV_MAP):
        value = os.getenv(name)
        if value:
            entries.append(
                {
                    "name": name,
                    "value": value,
                    "legacy": True,
                    "migrate_to": _LEGACY_ENV_MAP[name],
                }
            )
    for name in sorted(os.environ):
        if name.startswith("IACORRECT_"):
            entries.append(
                {"name": name, "value": os.environ[name], "legacy": False, "migrate_to": None}
            )
    return entries

def _warn_db_env_ignored(args: argparse.Namespace) -> None:
    """IACORRECT_DB_PATH addresses a single index: warn when a multi-project run ignores it."""
    multi_project = bool(getattr(args, "all_projects", False) or getattr(args, "with_deps", False))
    if multi_project and os.getenv("IACORRECT_DB_PATH"):
        print(
            "[IaCorrect] Avertissement : IACORRECT_DB_PATH est ignoré en mode multi-projet "
            "(--all / --with-deps) — une seule variable ne peut pas désigner plusieurs index.\n"
            "  Utilisez db_path par projet dans iacorrect.toml, ou --db pour un projet unique.",
            file=sys.stderr,
        )


#: P1 : flags avancés acceptés par le parser commun mais ignorés par les
#: commandes sans inférence (aucun appel LLM, aucun embedding, pas de
#: MemoryGuard). Les passer n'est pas une erreur (zéro rupture) : on avertit.
_ADV_INFERENCE_FLAGS: tuple[tuple[str, str], ...] = (
    ("inference_url", "--inference-url"),
    ("profile", "--profile"),
    ("llm_url", "--llm-url"),
    ("llm_model", "--llm-model"),
    ("embedding_model", "--embedding-model"),
    ("embedding_url", "--embedding-url"),
    ("max_ram_mb", "--max-ram-mb"),
    ("min_free_ram_mb", "--min-free-ram-mb"),
)


def _warn_ignored_flags(command: str, args: argparse.Namespace) -> None:
    """Warn when inference flags are accepted but silently ignored by a command.

    ``stats`` and ``query`` partagent le parser commun et acceptent donc toutes
    les options avancées, mais n'appellent jamais le LLM, ne vectorisent rien
    et ne démarrent pas de MemoryGuard. Ces flags ne changent rien : on avertit
    (stderr) puis on continue — zéro rupture.
    """
    ignored = [
        flag for attr, flag in _ADV_INFERENCE_FLAGS if getattr(args, attr, None) is not None
    ]
    if ignored:
        print(
            f"[IaCorrect] Avertissement : {' '.join(ignored)} ignoré(s) par la commande "
            f"'{command}' (aucun appel LLM, embeddings ni MemoryGuard dans cette commande).",
            file=sys.stderr,
        )


def _format_cell(value: object) -> str:
    """Render a query result cell as display text (NULL-aware, truncated, single-line)."""
    if value is None:
        return "NULL"
    text = " ".join(str(value).split())
    if len(text) > 80:
        text = text[:77] + "…"
    return text

