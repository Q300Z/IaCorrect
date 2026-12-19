"""Command-line interface for iacorrect."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx

from iacorrect.analyzer import analyze_issue
from iacorrect.benchmark import run_benchmark
from iacorrect.compare import run_comparison
from iacorrect.completion import SHELLS, render_completion
from iacorrect.config import Settings, WorkspaceConfig, effective_embedding_model
from iacorrect.db import IndexLockedError, connect
from iacorrect.embeddings import detect_gpu_embedding_url, make_embedder, probe_embedding_server
from iacorrect.index_lock import IndexRunBusyError, IndexRunLock
from iacorrect.indexer import EmbeddingModelMismatchError, get_stats, index_repository
from iacorrect.memory_guard import MemoryGuard, MemoryLimitExceeded
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import HybridRetriever, RetrievalHit, annotate_staleness
from iacorrect.workspace import WorkspaceRetriever


class CliError(RuntimeError):
    """User-facing CLI error with an actionable message (printed as-is, no traceback)."""


class IndexMissingError(CliError):
    """Raised when the index database does not exist yet for the requested target."""


class ShutdownRequested(RuntimeError):
    """Raised internally when the process receives SIGTERM (service stop, kill)."""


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


def _force_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr so every consumer decodes accents correctly.

    On Windows, piped output (agents, redirections) falls back to the legacy
    code page (cp1252 on French Windows), mangling accented characters; PEP 528
    ``reconfigure`` forces UTF-8 regardless of the console.
    """
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError, OSError):
            # already detached or non-text stream
            stream.reconfigure(encoding="utf-8", errors="replace")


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
    _require_index(s)
    return connect(s.db_path, read_only=True)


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


def _bounded_int(low: int, high: int | None, name: str) -> Callable[[str], int]:
    """argparse type factory: integer within [low, high], with an explicit error message."""

    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} attend un entier (ex. : {low})") from None
        if number < low or (high is not None and number > high):
            span = f"{low}" if high is None else f"{low} et {high}"
            raise argparse.ArgumentTypeError(f"{name} doit valoir entre {span} (reçu : {number})")
        return number

    return parse


def _bounded_float(low: float, high: float, name: str) -> Callable[[str], float]:
    """argparse type factory: float within [low, high], with an explicit error message."""

    def parse(value: str) -> float:
        try:
            number = float(value)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} attend un nombre (ex. : 0.35)") from None
        if number < low or number > high:
            raise argparse.ArgumentTypeError(
                f"{name} doit valoir entre {low} et {high} (reçu : {number})"
            )
        return number

    return parse


def _http_url(value: str) -> str:
    """argparse type factory: http(s) URL with a host (LLM/embedding server)."""
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise argparse.ArgumentTypeError(
            f"URL invalide : {value!r}\n"
            "  Attendu http(s)://hôte[:port][/chemin] (ex. : http://localhost:11434/v1)"
        )
    return value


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
                "  Créez-le ou vérifiez --db (ex. : --db .iacorrect/index.db)."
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
    if repo is not None:
        settings.repo_dir = repo.expanduser().resolve()
    if db is not None:
        settings.db_path = db.expanduser().resolve()
    return settings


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
        f"[storage]\n"
        f'data_dir = "./.iacorrect"\n\n'
        f"[memory]\n"
        f"max_ram_percent = {settings.max_ram_percent}\n"
        f"min_free_ram_mb = {settings.min_free_ram_mb}\n"
        f"embed_batch_size = {settings.embed_batch_size}\n"
        f"index_batch_files = {settings.index_batch_files}\n\n"
        f"[index]\n"
        f"# Dossiers et motifs supplémentaires à exclure lors de l'indexation\n"
        f"exclude_dirs = []\n"
        f"exclude_patterns = []\n\n"
        f"[projects.{proj_name}]\n"
        f'path = "."\n'
        f'db_path = ".iacorrect/index.db"\n'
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


def _apply_cli_overrides(s: Settings, args: argparse.Namespace) -> Settings:
    """Apply CLI overrides on top of resolved settings — single resolution point (P1-6).

    Historically only ``index`` applied the inference flags, so
    ``search --embedding-url`` (accepted by the shared parser) was silently
    ignored. Every command that resolves settings now goes through this
    function: resolution order is CLI flags > iacorrect.toml > env vars >
    defaults. Flags belonging to another subparser are absent from ``args``
    (getattr guards), e.g. ``--summary-url`` on ``search``.
    """
    if getattr(args, "llm_url", None):
        s.llm_base_url = args.llm_url
    if getattr(args, "llm_model", None):
        s.llm_model = args.llm_model
    if getattr(args, "embedding_model", None):
        s.embedding_model = args.embedding_model
    if getattr(args, "embedding_url", None):
        s.embedding_url = args.embedding_url
    if getattr(args, "summary_url", None):
        s.summary_llm_base_url = args.summary_url
    if getattr(args, "summary_model", None):
        s.summary_llm_model = args.summary_model
    if getattr(args, "workers", None) is not None:
        s.summary_workers = max(1, args.workers)
    if getattr(args, "max_cochange_files", None) is not None:
        s.max_cochange_files = max(2, args.max_cochange_files)
    return _apply_memory_overrides(s, args)


def _maybe_start_gpu_sidecar(s: Settings) -> None:
    """P1-7 : lance le sidecar GPU d'embeddings si aucun serveur n'est joignable.

    No-op si une URL d'embeddings est configurée explicitement, si le mode
    ``IACORRECT_GPU_SIDECAR=off`` est actif, ou si le conteneur tourne déjà.
    Jamais bloquant : un échec de lancement retombe silencieusement sur CPU.
    Appelée avant toute résolution d'identité vectorielle (P0-2) pour que la
    détection (P1-4) voie le serveur fraîchement lancé.
    """
    if s.embedding_url:
        return  # config explicite : le sidecar ne touche à rien
    try:
        from iacorrect.gpu_sidecar import ensure_gpu_sidecar

        ensure_gpu_sidecar()
    except Exception:  # le sidecar ne doit jamais bloquer une commande
        logging.getLogger(__name__).debug(
            "Lancement automatique du sidecar GPU impossible", exc_info=True
        )


def _confirm_summarize_parallel(model: str, base_url: str, workers: int) -> bool:
    """Prompt user to confirm Ollama parallelization setup before running --summarize."""
    print(
        "\n[IaCorrect] Phase d'optimisation par résumés (--summarize) :\n"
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
        answer = input("Confirmer et lancer la génération des résumés ? [y/N] ").strip().lower()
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


# Query terms signalling the user is after tests / docs / config rather than code.
_TEST_QUERY_TERMS = frozenset({"test", "tests", "testing", "junit", "spec", "specs"})
_DOC_QUERY_TERMS = frozenset({"doc", "docs", "documentation", "readme", "guide", "manual", "wiki"})
_CONFIG_QUERY_TERMS = frozenset(
    {"config", "configuration", "settings", "properties", "param", "params"}
)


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
    """Suggest --include-tests when the query targets non-code but every hit is code."""
    tokens = set(query.lower().replace("_", " ").replace("'", " ").split())
    wants_test = bool(tokens & _TEST_QUERY_TERMS)
    wants_doc = bool(tokens & _DOC_QUERY_TERMS)
    wants_config = bool(tokens & _CONFIG_QUERY_TERMS)
    if not (wants_test or wants_doc or wants_config):
        return
    roles = {_path_role_hint(h.file_path) for h in hits}
    if (wants_test and "test" in roles) or (wants_doc and "doc" in roles):
        return
    if wants_config and "config" in roles:
        return
    print(
        "[IaCorrect] La requête cible des tests/docs/config alors que les résultats sont du code.\n"
        "  Relancez avec --include-tests pour élargir la recherche à ces rôles.",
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
    from iacorrect.embeddings import detect_gpu_embedding_url
    from iacorrect.gpu_sidecar import sidecar_mode

    source, toml_path = _explain_config_source(args)
    raw = _read_raw_toml(toml_path)
    # Détection mémoïsée (P1-4) : déjà sondée par effective_embedding_model
    # ci-dessous — aucun appel réseau supplémentaire.
    gpu_url = detect_gpu_embedding_url()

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
            _resolve_settings(ws, project_name, args.repo, args.db, args.config), args
        )
    except OSError as exc:
        raise CliError(f"Configuration illisible : {exc}") from exc

    llm_sec = raw.get("llm") or {}
    emb_sec = raw.get("embeddings") or {}
    mem_sec = raw.get("memory") or {}
    storage_sec = raw.get("storage") or {}
    proj_sec = (raw.get("projects") or {}).get(project_name or "") or {}

    def origin(cli_attr: str | None, toml_hit: bool, env_vars: tuple[str, ...]) -> str:
        if cli_attr is not None and getattr(args, cli_attr, None) is not None:
            return "CLI"
        if toml_hit:
            return "iacorrect.toml"
        for var in env_vars:
            if os.getenv(var):
                return f"env ({var})"
        return "défaut"

    def shown(value: object) -> str:
        return "—" if value is None else str(value)

    rows: list[tuple[str, str, str]] = [
        (
            "LLM — base URL",
            shown(s.llm_base_url),
            origin(
                "llm_url",
                llm_sec.get("base_url") is not None,
                ("IACORRECT_LLM_BASE_URL", "LLM_BASE_URL"),
            ),
        ),
        (
            "LLM — modèle",
            shown(s.llm_model),
            origin(
                "llm_model",
                llm_sec.get("model") is not None,
                ("IACORRECT_LLM_MODEL", "LLM_MODEL"),
            ),
        ),
        (
            "Résumés LLM — base URL",
            shown(s.summary_llm_base_url),
            origin(
                "summary_url",
                llm_sec.get("summary_base_url") is not None,
                (
                    "IACORRECT_SUMMARY_LLM_BASE_URL",
                    "SUMMARY_LLM_BASE_URL",
                    "IACORRECT_LLM_BASE_URL",
                    "LLM_BASE_URL",
                ),
            ),
        ),
        (
            "Résumés LLM — modèle",
            shown(s.summary_llm_model),
            origin(
                "summary_model",
                llm_sec.get("summary_model") is not None,
                ("IACORRECT_SUMMARY_LLM_MODEL", "SUMMARY_LLM_MODEL"),
            ),
        ),
        (
            "Embeddings — modèle",
            shown(s.embedding_model),
            origin(
                "embedding_model",
                emb_sec.get("model") is not None,
                ("IACORRECT_EMBEDDING_MODEL", "EMBEDDING_MODEL"),
            ),
        ),
        (
            "Embeddings — serveur URL",
            shown(s.embedding_url) if s.embedding_url else "(auto-détection / CPU)",
            origin(
                "embedding_url",
                emb_sec.get("base_url") is not None,
                ("IACORRECT_EMBEDDING_URL", "EMBEDDING_URL"),
            ),
        ),
        (
            "Embeddings — identité (contrat de l'index)",
            effective_embedding_model(s),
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

[llm]
# base_url = "http://localhost:11434/v1"   # Ollama ou serveur OpenAI-compatible
# model = "qwen4:32b"

[embeddings]
# base_url = "http://localhost:8090/v1"    # serveur d'embeddings GPU (auto-détecté sinon)
# model = "jinaai/jina-embeddings-v2-base-code"

[storage]
# data_dir = "./data"

[projects.{name}]
vcs = "auto"
path = "."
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
    print(f'  projet : {project_name} (path = ".")')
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
    known_sections = {"llm", "embeddings", "storage", "memory", "index", "projects"}
    known_section_keys: dict[str, set[str]] = {
        "llm": {"base_url", "model", "summary_base_url", "summary_model", "summary_workers"},
        "embeddings": {"model", "base_url"},
        "storage": {"data_dir", "cache_dir"},
        "memory": {
            "max_ram_mb",
            "max_ram_percent",
            "min_free_ram_mb",
            "embed_batch_size",
            "index_batch_files",
        },
        "index": {"exclude_dirs", "exclude_patterns"},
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
                if "path" not in pdata:
                    add("Projets", "FAIL", f"Projet '{pname}'", "Clé 'path' manquante.",
                        f"Exemple : [projects.{pname}]\n  path = \"./mon-repo\"")
                    continue
                raw_path = Path(str(pdata["path"])).expanduser()
                proj_path = (
                    raw_path.resolve()
                    if raw_path.is_absolute()
                    else (toml_path.parent / raw_path).resolve()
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
            if value is not None and not str(value).startswith(("http://", "https://")):
                add("Toml", "FAIL", "[embeddings].base_url", f"URL invalide : {value!r}",
                    "Attendu : http://hôte:port[/préfixe]")

    # --- 5. Résolution complète (catch-all) ----------------------------------
    try:
        _apply_cli_overrides(
            _resolve_settings(ws, args.project, args.repo, args.db, args.config), args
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

    settings = _apply_cli_overrides(_resolve_settings(ws, args.project, args.repo, args.db, args.config), args)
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

    # --- 3. Backends ---
    probe = not args.no_probe

    # Embeddings : backend effectivement utilisé (config explicite > détection
    # auto GPU > CPU fastembed) + sonde joignabilité.
    explicit_url = settings.embedding_url
    backend_url: str | None = None
    if explicit_url:
        backend_desc = f"serveur distant (config explicite) : {explicit_url}"
        backend_url = explicit_url
    else:
        detected = detect_gpu_embedding_url()
        if detected:
            backend_desc = f"serveur GPU (détection auto) : {detected}"
            backend_url = detected
        else:
            backend_desc = f"CPU (fastembed) : {settings.embedding_model}"
    if backend_url and probe:
        # Sonde générique OpenAI-compatible (même protocole GET /v1/models que
        # les embeddings — probe_embedding_server ne fait pas d'appel d'embedding).
        if probe_embedding_server(backend_url):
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
            if runtime:
                add(
                    "Backends",
                    "INFO",
                    "Sidecar GPU",
                    f"Runtime {runtime} détecté : le sidecar GPU sera lancé automatiquement "
                    "au prochain index/search (IACORRECT_GPU_SIDECAR=off pour désactiver).",
                )

    # LLM : pures dépendances optionnelles (analyze, --summarize) → jamais FAIL.
    for label, url in (
        ("LLM principal", settings.llm_base_url),
        ("LLM résumés", settings.summary_llm_base_url),
    ):
        if not probe:
            add("Backends", "INFO", label, f"{url} — sonde ignorée (--no-probe)")
            continue
        if probe_embedding_server(url):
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

    # --- 4. Environnement ---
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


_HELP_ALL_NOTE = (
    "Advanced options (LLM, embeddings, memory) are hidden from the default "
    "help; use --help-all to display them (e.g. `iacorrect index --help-all`)."
)


def _version_string() -> str:
    """Version installée (P1) : ``importlib.metadata`` d'abord, ``__version__`` en repli.

    ``importlib.metadata.version("iacorrect")`` reflète la distribution réellement
    installée (installations éditables comprises) ; le repli sur
    ``iacorrect.__version__`` couvre l'usage direct depuis les sources sans
    installation. ``iacorrect.__version__`` est gardé aligné sur
    ``pyproject.toml`` par ``tests/test_cli_help.py`` (anti-dérive).
    """
    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _dist_version

        return _dist_version("iacorrect")
    except PackageNotFoundError:
        from iacorrect import __version__

        return __version__


def build_parser(*, full_help: bool = False) -> argparse.ArgumentParser:
    """Parser argparse complet — extrait de `main()` pour inspection par les
    tests (spec d'arguments partagée, P2-10 : `tests/test_tool_spec.py`).
    Aucun effet de bord : construction pure.

    E5 (aide épurée, zéro rupture) : les options avancées (--llm-url,
    --llm-model, --embedding-model, --embedding-url, --max-ram-mb,
    --min-free-ram-mb) sont masquées du help par défaut (``argparse.SUPPRESS``)
    tout en restant pleinement fonctionnelles ; ``full_help=True`` (utilisé par
    ``--help-all``, traité en pré-parse dans ``main()``) les révèle. Les options
    communes sont regroupées dans des groupes nommés.
    """

    def _adv_help(text: str) -> str:
        """Help d'une option avancée : visible seulement en mode full_help."""
        return text if full_help else argparse.SUPPRESS

    common = argparse.ArgumentParser(add_help=False)
    grp_common = common.add_argument_group("Configuration & workspace")
    grp_common.add_argument(
        "--config", type=Path, default=None, help="Path to iacorrect.toml (ex. : ./iacorrect.toml)"
    )
    grp_common.add_argument(
        "--project", type=str, default=None, help="Project name in iacorrect.toml"
    )
    grp_common.add_argument(
        "--all", dest="all_projects", action="store_true", help="All workspace projects"
    )
    grp_common.add_argument(
        "--with-deps",
        action="store_true",
        help="Include transitive depends_on projects",
    )
    grp_common.add_argument(
        "--repo", type=Path, default=None, help="Override repository path (ex. : ~/mon-projet)"
    )
    grp_common.add_argument(
        "--db", type=Path, default=None, help="Override SQLite DB path (ex. : .iacorrect/index.db)"
    )
    grp_adv = common.add_argument_group("Advanced options (LLM, embeddings, memory)")
    grp_adv.add_argument(
        "--llm-url",
        type=_http_url,
        default=None,
        help=_adv_help("Override LLM base URL (ex. : http://localhost:11434/v1)"),
    )
    grp_adv.add_argument(
        "--llm-model", default=None, help=_adv_help("Override LLM model for analysis (ex. : qwen4:32b)")
    )
    grp_adv.add_argument(
        "--embedding-model",
        default=None,
        help=_adv_help(
            "Override fastembed embedding model (ex. : jinaai/jina-embeddings-v2-base-code)"
        ),
    )
    grp_adv.add_argument(
        "--embedding-url",
        type=_http_url,
        default=None,
        help=_adv_help(
            "OpenAI-compatible embeddings server URL for GPU embeddings "
            "(ex. : http://localhost:8090/v1). Overrides IACORRECT_EMBEDDING_URL env var."
        ),
    )
    grp_adv.add_argument(
        "--max-ram-mb",
        type=_bounded_int(128, None, "--max-ram-mb"),
        default=None,
        help=_adv_help(
            "Max process RSS in MiB before MemoryGuard aborts/kills "
            "(default: 70%% of host RAM, ex. : 4096)"
        ),
    )
    grp_adv.add_argument(
        "--min-free-ram-mb",
        type=_bounded_int(0, None, "--min-free-ram-mb"),
        default=None,
        help=_adv_help("Minimum free host RAM in MiB to preserve (default: 1024, ex. : 1024)"),
    )

    parser = argparse.ArgumentParser(
        prog="iacorrect",
        description="Codebase Intelligence POC (SQLite + FTS5 + sqlite-vec + Qwen4)",
        epilog=_HELP_ALL_NOTE,
    )
    # P1 : `iacorrect --version` (version de la distribution installée).
    parser.add_argument(
        "--version",
        action="version",
        version=f"{parser.prog} {_version_string()}",
        help="Show the installed version and exit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_idx = sub.add_parser(
        "index", parents=[common], help="Index or incrementally update repository"
    )
    p_idx.add_argument("--full", action="store_true", help="Rebuild index from scratch")
    p_idx.add_argument(
        "--force-reembed",
        action="store_true",
        help="Autoriser le rebuild complet si le modèle/dimension d'embedding a changé "
        "(sans cette option, l'index est préservé et la commande échoue avec des explications)",
    )
    p_idx.add_argument(
        "--summarize",
        action="store_true",
        help="Generate business summaries for unsummarized Java classes via LLM",
    )
    p_idx.add_argument(
        "--max-summaries",
        type=_bounded_int(0, 100000, "--max-summaries"),
        default=60,
        help="Max classes to summarize (default: 60, ex. : 60)",
    )
    p_idx.add_argument(
        "--summary-url",
        type=_http_url,
        default=None,
        help="Override LLM base URL for --summarize "
        "(default: IACORRECT_SUMMARY_LLM_BASE_URL or IACORRECT_LLM_BASE_URL)",
    )
    p_idx.add_argument(
        "--summary-model",
        default=None,
        help="Override LLM model for --summarize "
        "(default: IACORRECT_SUMMARY_LLM_MODEL or qwen2.5-coder:7b)",
    )
    p_idx.add_argument(
        "--workers",
        type=_bounded_int(1, 64, "--workers"),
        default=None,
        help="Parallel workers for --summarize "
        "(default: IACORRECT_SUMMARY_WORKERS or 4, ex. : 4)",
    )
    p_idx.add_argument(
        "--max-cochange-files",
        type=_bounded_int(1, None, "--max-cochange-files"),
        default=None,
        help="Ignore commits touching more than N files for co_changes (default: 15, ex. : 15)",
    )
    p_idx.add_argument(
        "--generate-commit-messages",
        action="store_true",
        help=(
            "Draft messages with the LLM for commits whose VCS message is empty "
            "(from indexed file context only; stored with source='llm')"
        ),
    )
    p_idx.add_argument(
        "--max-commit-messages",
        type=_bounded_int(0, 100000, "--max-commit-messages"),
        default=100,
        help="Max empty-message commits to draft per run with --generate-commit-messages (0 = all, default: 100)",
    )
    p_idx.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive Ollama parallelization confirmation on --summarize",
    )

    p_stats = sub.add_parser("stats", parents=[common], help="Show index statistics")
    # P1 : surface homogène — `stats` émet déjà du JSON par défaut ; le flag est
    # accepté (no-op assumé) pour la cohérence avec doctor/config/query/search/analyze.
    p_stats.add_argument(
        "--json",
        action="store_true",
        help="Output as JSON (already the default output of this command; flag "
        "accepted for consistency with the other data commands)",
    )

    p_doc = sub.add_parser(
        "doctor",
        parents=[common],
        help="Diagnose configuration, index coherence and backends",
    )
    p_doc.add_argument("--json", action="store_true", help="Output the report as JSON")
    p_doc.add_argument(
        "--no-probe", action="store_true", help="Skip network probes (LLM / embeddings servers)"
    )

    p_cfg = sub.add_parser(
        "config", parents=[common], help="Show / create / validate the configuration"
    )
    p_cfg.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=["show", "init", "validate"],
        help="Configuration action: show (default), init (write a template "
        "iacorrect.toml), validate (check the resolved configuration)",
    )
    p_cfg.add_argument(
        "--json", action="store_true", help="Output the resolved configuration as JSON"
    )
    p_cfg.add_argument(
        "--name",
        default=None,
        help="Project name for `config init` (default: repository directory name)",
    )
    p_cfg.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing iacorrect.toml (`config init` only)",
    )

    p_query = sub.add_parser(
        "query",
        parents=[common],
        help="Run a read-only SQL query against the index (structural enumeration)",
    )
    p_query.add_argument(
        "--sql",
        required=True,
        help='SQL query (SELECT/WITH/PRAGMA/EXPLAIN only, ex. : --sql "SELECT name FROM symbols")',
    )
    p_query.add_argument("--json", action="store_true", help="Output rows as JSON")
    p_query.add_argument(
        "--max-rows", type=int, default=100, help="Max rows to display (0 = unlimited, default 100)"
    )

    p_search = sub.add_parser("search", parents=[common], help="Run hybrid search")
    p_search.add_argument("query", help='Search query (ex. : "refresh token null overwrite")')
    p_search.add_argument(
        "--mode",
        choices=("fts", "vector", "hybrid_rrf", "hybrid_graph", "intent"),
        default="hybrid_graph",
        help=(
            "Search mode (default: hybrid_graph). Recommended: hybrid_graph, "
            "hybrid_rrf, intent. Debug-only (single retrieval stage, for "
            "troubleshooting): fts = lexical only, vector = semantic only."
        ),
    )
    p_search.add_argument(
        "--top",
        type=_bounded_int(1, 200, "--top"),
        default=10,
        metavar="N",
        help="Number of results (default: 10, ex. : 10)",
    )
    p_search.add_argument("--include-tests", "--all-roles", action="store_true")
    p_search.add_argument(
        "--scope",
        default=None,
        metavar="PATHS",
        help="Préfixes de dossiers (séparés par des virgules, ex. : src/main/java,src/test) "
        "pour restreindre les résultats ; repli sur la recherche globale si moins "
        "de 3 résultats correspondent au périmètre",
    )
    p_search.add_argument("--json", action="store_true", help="Output search hits as JSON")
    p_search.add_argument(
        "--min-sim",
        type=_bounded_float(0.0, 1.0, "--min-sim"),
        default=None,
        metavar="FLOAT",
        help="Drop hits without lexical evidence whose best vector similarity "
        "is below this value (0..1, ex. : 0.45)",
    )
    p_search.add_argument(
        "--explain", action="store_true", help="Show matched symbol signature/details"
    )
    p_search.add_argument(
        "--no-reindex",
        action="store_true",
        help="Ne pas ré-indexer avant la recherche (résultats potentiellement obsolètes acceptés)",
    )

    p_analyze = sub.add_parser(
        "analyze", parents=[common], help="Analyze an issue end-to-end with LLM"
    )
    p_analyze.add_argument(
        "issue", help='Issue description (ex. : "Le token se vide après refresh")'
    )
    p_analyze.add_argument(
        "--top",
        type=_bounded_int(1, 200, "--top"),
        default=12,
        metavar="N",
        help="Number of context files (default: 12, ex. : 12)",
    )
    p_analyze.add_argument(
        "--max-tool-turns",
        type=_bounded_int(1, 20, "--max-tool-turns"),
        default=3,
        help="Max Pass 2 indexed tool-calling turns (default: 3, ex. : 3)",
    )
    # P1 : export machine de l'analyse complète (pass1, candidates, test_files,
    # tool_trace, diagnosis, metrics) — le rapport texte reste le défaut (zéro rupture).
    p_analyze.add_argument(
        "--json",
        action="store_true",
        help="Output the full analysis (pass1, candidates, test_files, tool_trace, "
        "diagnosis, metrics) as JSON instead of the text report",
    )

    p_bench = sub.add_parser(
        "benchmark", help="Advanced: Recall@K benchmark on real commits (needs git history)"
    )
    p_bench.add_argument(
        "--limit",
        type=_bounded_int(1, 10000, "--limit"),
        default=40,
        metavar="N",
        help="Max commits to evaluate (default: 40, ex. : 40)",
    )

    p_cmp = sub.add_parser(
        "compare",
        help="Advanced: compare indexed (iacorrect) vs unindexed OpenCode-style agent",
    )
    p_cmp.add_argument(
        "--max-turns",
        type=_bounded_int(1, 100, "--max-turns"),
        default=12,
        metavar="N",
        help="Max agent turns (default: 12, ex. : 12)",
    )

    p_comp = sub.add_parser(
        "completion",
        help="Print a shell completion script (source it or install it)",
    )
    p_comp.add_argument("shell", choices=SHELLS, help="Target shell")

    # E5 : la note --help-all est également affichée dans le help de chaque
    # sous-commande (découvrabilité, même quand --help est appelé partout).
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for subparser in action.choices.values():
                subparser.epilog = _HELP_ALL_NOTE

    return parser


def main() -> None:
    # E5 : `--help-all` révèle les options avancées masquées du help par défaut.
    # Traité en pré-parse (retrait du flag avant argparse) pour fonctionner
    # aussi sur les commandes à arguments obligatoires
    # (ex. `iacorrect search --help-all` sans requête positionnelle).
    argv = sys.argv[1:]
    if "--help-all" in argv:
        stripped = [a for a in argv if a != "--help-all"]
        build_parser(full_help=True).parse_args([*stripped, "-h"])
        return

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    _install_signal_handlers()
    _force_utf8_stdio()

    parser = build_parser()
    args = parser.parse_args()

    try:
        _validate_target_paths(args)
        if args.command in ("index", "stats", "search", "analyze", "query"):
            need_ws = bool(args.project or args.all_projects or args.with_deps)
            ws = _load_workspace(
                args.config, need_ws=need_ws, repo=getattr(args, "repo", None)
            )
        elif args.command == "doctor":
            # Doctor ne rejette jamais une config illisible : il la rapporte.
            try:
                need_ws = bool(args.project or args.all_projects or args.with_deps)
                ws = _load_workspace(args.config, need_ws=need_ws, repo=getattr(args, "repo", None))
            except OSError:
                ws = None
        elif args.command == "config":
            # `config show` liste aussi les projets du workspace : chargement
            # tolérant ; une config illisible est signalée proprement par la commande.
            # `config validate` reçoit même une config partiellement invalide
            # (ValueError : vcs inconnu, etc.) pour la rapporter au lieu de planter.
            try:
                ws = _load_workspace(args.config, need_ws=True, repo=getattr(args, "repo", None))
            except OSError:
                ws = None
            except ValueError as exc:
                # TOMLDecodeError ⊂ ValueError : laisser le handler générique de
                # main() produire « Configuration TOML invalide » (exit 1).
                if isinstance(exc, tomllib.TOMLDecodeError):
                    raise
                if getattr(args, "action", "show") == "validate":
                    ws = None
                else:
                    raise CliError(f"Configuration invalide : {exc}") from exc
        else:
            ws = None
        _dispatch(parser, args, ws)
    except tomllib.TOMLDecodeError as exc:
        print(
            f"\n[IaCorrect] Configuration TOML invalide : {exc}\n"
            "  Vérifiez la syntaxe du fichier iacorrect.toml (ex. : sections [projects.NOM]).",
            file=sys.stderr,
        )
        sys.exit(1)
    except MemoryLimitExceeded as exc:
        print(f"\n[IaCorrect MEMORY GUARD] Opération interrompue : {exc}", file=sys.stderr)
        sys.exit(137)
    except ShutdownRequested as exc:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)  # second kill = immediate termination
        hint = _interrupt_hint(args.command)
        print(f"\n[IaCorrect] {exc}\n{hint}", file=sys.stderr)
        sys.exit(143)
    except KeyboardInterrupt:
        signal.signal(signal.SIGINT, signal.SIG_DFL)  # second Ctrl+C = immediate termination
        hint = _interrupt_hint(args.command)
        print(f"\n[IaCorrect] Interrompu par l'utilisateur (Ctrl+C).\n{hint}", file=sys.stderr)
        sys.exit(130)
    except (CliError, IndexLockedError, IndexRunBusyError, EmbeddingModelMismatchError) as exc:
        print(f"\n[IaCorrect] {exc}", file=sys.stderr)
        sys.exit(1)
    except sqlite3.DatabaseError as exc:
        print(
            f"\n[IaCorrect] Erreur SQLite : {exc}\n"
            "  Index manquant, illisible ou verrouillé. Si l'index n'existe pas encore :\n"
            "    iacorrect index [--full]",
            file=sys.stderr,
        )
        sys.exit(1)
    except httpx.HTTPError as exc:
        print(
            f"\n[IaCorrect] Échec de communication avec le serveur LLM : {exc}\n"
            "  Vérifiez que le serveur est démarré et accessible (URL dans iacorrect.toml\n"
            "  ou --llm-url) et que le modèle est disponible (ex. : ollama pull <modèle>).",
            file=sys.stderr,
        )
        sys.exit(1)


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


def _dispatch(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    ws: WorkspaceConfig | None,
) -> None:
    _warn_db_env_ignored(args)
    if args.command == "completion":
        print(render_completion(args.shell), end="")
        return
    if args.command == "config":
        action = getattr(args, "action", "show")
        if action == "init":
            _cmd_config_init(args)
        elif action == "validate":
            _cmd_config_validate(args, ws)
        else:
            _cmd_config_show(args, ws)
        return
    if args.command == "index":
        if args.summarize and not args.yes:
            ref_settings = (
                ws.settings_for_project(next(iter(ws.projects)))
                if args.all_projects and ws is not None and ws.projects
                else _resolve_settings(ws, args.project, args.repo, args.db, args.config)
            )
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
            embedders: dict[tuple[str, Path, str | None], EmbedderProtocol] = {}
            guard_settings = _apply_cli_overrides(
                ws.settings_for_project(next(iter(ws.projects)), respect_db_env=False)
                if ws.projects
                else Settings.from_toml()
            )
            _maybe_start_gpu_sidecar(guard_settings)
            with (
                IndexRunLock(repo_hint=f"multi-projet : {ws.root_dir}"),
                MemoryGuard.from_settings(guard_settings, hard_kill=True) as guard,
            ):
                for pname in ws.projects:
                    s = _apply_cli_overrides(
                        ws.settings_for_project(pname, respect_db_env=False)
                    )
                    key = (s.embedding_model, s.cache_dir, s.embedding_url)
                    shared_embedder = embedders.get(key)
                    if shared_embedder is None:
                        shared_embedder = make_embedder(
                            s.embedding_model, s.cache_dir, s.embedding_url
                        )
                        embedders[key] = shared_embedder
                    results[pname] = index_repository(
                        s,
                        full=args.full,
                        force_reembed=args.force_reembed,
                        summarize=args.summarize,
                        max_summaries=args.max_summaries,
                        generate_commit_messages=args.generate_commit_messages,
                        max_generated_commit_messages=args.max_commit_messages,
                        embedder=shared_embedder,
                        memory_guard=guard,
                    )
            print(json.dumps(results, indent=2, ensure_ascii=False))
        else:
            s = _apply_cli_overrides(
                _resolve_settings(ws, args.project, args.repo, args.db, args.config), args
            )
            if ws is None:
                _ensure_default_toml(s)
            _maybe_start_gpu_sidecar(s)
            with (
                IndexRunLock(repo_hint=str(s.repo_dir)),
                MemoryGuard.from_settings(s, hard_kill=True) as guard,
            ):
                res = index_repository(
                    s,
                    full=args.full,
                    force_reembed=args.force_reembed,
                    summarize=args.summarize,
                    max_summaries=args.max_summaries,
                    generate_commit_messages=args.generate_commit_messages,
                    max_generated_commit_messages=args.max_commit_messages,
                    memory_guard=guard,
                )
            print(json.dumps(res, indent=2, ensure_ascii=False))

    elif args.command == "stats":
        _warn_ignored_flags("stats", args)
        if args.all_projects:
            if ws is None:
                parser.error("--all requires --config or iacorrect.toml in current directory")
            all_stats = {}
            for pname in ws.projects:
                s = ws.settings_for_project(pname)
                conn = _open_readonly(s)
                try:
                    all_stats[pname] = get_stats(conn)
                finally:
                    conn.close()
            print(json.dumps(all_stats, indent=2, ensure_ascii=False))
        else:
            s = _resolve_settings(ws, args.project, args.repo, args.db, args.config)
            _warn_index_repo_mismatch(s)
            conn = _open_readonly(s)
            try:
                print(json.dumps(get_stats(conn), indent=2, ensure_ascii=False))
            finally:
                conn.close()

    elif args.command == "doctor":
        _cmd_doctor(args, ws)

    elif args.command == "query":
        _warn_ignored_flags("query", args)
        s = _resolve_settings(ws, args.project, args.repo, args.db, args.config)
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
            truncated = bool(args.max_rows) and len(rows) > args.max_rows
            if truncated:
                rows = rows[: args.max_rows]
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
                    f"… ({args.max_rows} lignes affichées sur un total supérieur ; "
                    "--max-rows 0 pour tout voir, --json pour un export complet)",
                    file=sys.stderr,
                )
        finally:
            conn.close()

    elif args.command == "search":
        s = _apply_cli_overrides(
            _resolve_settings(ws, args.project, args.repo, args.db, args.config), args
        )
        is_workspace_search = ws is not None and args.project and args.with_deps
        scope_list = [
            p for p in (getattr(args, "scope", None) or "").split(",") if p.strip()
        ] or None
        if not is_workspace_search:
            # Check before loading the embedding model (~600 MB) to fail fast.
            _require_index(s)
            _warn_index_repo_mismatch(s)
        with MemoryGuard.from_settings(s, hard_kill=True) as guard:
            _maybe_start_gpu_sidecar(s)
            embedder = make_embedder(s.embedding_model, s.cache_dir, s.embedding_url)
            # Freshness gate: re-index changed files before searching so returned
            # line spans match the current on-disk state (skip on --no-reindex and
            # for multi-project workspace search, which spans several DBs).
            if not is_workspace_search and not getattr(args, "no_reindex", False):
                _refresh_index_before_search(s, embedder, guard)
            if not is_workspace_search:
                # After the freshness gate: a mismatch would have forced a rebuild
                # already; this catches --no-reindex and stale indexes instead of
                # silently returning cross-space results.
                _assert_index_embedding_matches(s)
            if is_workspace_search:
                with WorkspaceRetriever(ws, args.project, embedder) as retriever:
                    hits = retriever.search_files(
                        lexical_query=args.query,
                        semantic_query=args.query,
                        mode=args.mode,
                        top_k=args.top,
                        include_tests=args.include_tests,
                        search_scope=scope_list,
                    )
            else:
                conn = _open_readonly(s)
                try:
                    retriever_single = HybridRetriever(conn, embedder)
                    hits = retriever_single.search_files(
                        lexical_query=args.query,
                        semantic_query=args.query,
                        mode=args.mode,
                        top_k=args.top,
                        include_tests=args.include_tests,
                        search_scope=scope_list,
                    )
                    # Flag results whose file changed on disk since it was indexed.
                    annotate_staleness(conn, hits, s.repo_dir)
                finally:
                    conn.close()

        min_sim = getattr(args, "min_sim", None)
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
                }
                for h in hits
            ]
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            if not hits:
                indexed_count = 0
                non_code_count = 0
                if s.db_path.is_file():
                    c_chk = connect(s.db_path, read_only=True)
                    try:
                        indexed_count = int(
                            c_chk.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                        )
                        non_code_count = int(
                            c_chk.execute(
                                "SELECT COUNT(*) FROM files WHERE file_role != 'code'"
                            ).fetchone()[0]
                        )
                    finally:
                        c_chk.close()
                if indexed_count == 0:
                    print(
                        "L'index est vide (0 fichier indexé) — vérifiez les exclusions ou extensions supportées."
                    )
                elif dropped:
                    # Only suggest widening the role scope when it is not already enabled.
                    include_hint = ", ou utilisez --include-tests" if not args.include_tests else ""
                    print(
                        f"Aucun résultat au-dessus du seuil --min-sim {min_sim} — "
                        f"abaissez le seuil, vérifiez la requête{include_hint}."
                    )
                else:
                    print("Aucun résultat trouvé.")
                    # Only suggest --include-tests when the index actually contains non-code
                    # files; otherwise a code-only search already covers the whole corpus and
                    # the hint would be misleading noise.
                    if not args.include_tests and non_code_count > 0:
                        print(
                            "Astuce : relancez avec --include-tests (ou --all-roles) pour inclure "
                            "les tests, la documentation et les fichiers de configuration."
                        )
            for i, h in enumerate(hits, start=1):
                proj_tag = f"[{h.project}] " if h.project else ""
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
                    f"{i:2d}. {proj_tag}{loc}{sym_tag}  "
                    f"(score={h.score:.4f}{sim_tag}, via={','.join(h.sources)}){stale_tag}"
                )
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
            if hits and not args.include_tests:
                _maybe_hint_widen_roles(args.query, hits)

    elif args.command == "analyze":
        s = _apply_cli_overrides(_resolve_settings(ws, args.project, args.repo, args.db, args.config), args)
        if not (ws is not None and args.project and args.with_deps):
            _require_index(s)
            _warn_index_repo_mismatch(s)
            _maybe_start_gpu_sidecar(s)
            _assert_index_embedding_matches(s)
        with MemoryGuard.from_settings(s, hard_kill=True) as guard:
            if ws is not None and args.project and args.with_deps:
                res = analyze_issue(
                    args.issue,
                    s,
                    top_k=args.top,
                    max_tool_turns=args.max_tool_turns,
                    workspace=ws,
                    project_name=args.project,
                    memory_guard=guard,
                )
            else:
                res = analyze_issue(
                    args.issue,
                    s,
                    top_k=args.top,
                    max_tool_turns=args.max_tool_turns,
                    memory_guard=guard,
                )
        if args.json:
            # P1 : export machine complet (zéro rupture : le rapport texte reste
            # le défaut sans --json).
            print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
            return
        print("=== PASS 1 (LLM Query Plan) ===")
        print(json.dumps(res["pass1"], indent=2, ensure_ascii=False))
        print("\n=== CANDIDATES ===")
        for c in res["candidates"]:
            proj_tag = f"[{c['project']}] " if c.get("project") else ""
            print(
                f"- {proj_tag}{c['file_path']}:{c['start_line']}-{c['end_line']} "
                f"[{c['symbol']}] ({','.join(c['sources'])})"
            )
        print("\n=== PASS 2 (Diagnosis) ===")
        print(res["diagnosis"])

    elif args.command == "benchmark":
        settings = Settings()
        res = run_benchmark(settings, limit=args.limit)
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

    elif args.command == "compare":
        settings = Settings()
        res = run_comparison(settings, max_turns=args.max_turns)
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
