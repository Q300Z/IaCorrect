"""Configuration settings and multi-project workspace loader for iacorrect."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from iacorrect.extractors import default_excluded_dirs, default_excluded_extensions
from iacorrect.vcs import BACKENDS

#: Modes de recherche acceptés dans ``[search].mode`` (miroir des ``choices``
#: du drapeau ``--mode`` ; défini ici pour éviter un import circulaire du
#: retriever).
_SEARCH_MODES = frozenset(("fts", "vector", "hybrid_rrf", "hybrid_graph", "intent"))


def load_dotenv(path: Path) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ without overwriting existing keys."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key and key not in os.environ:
            os.environ[key] = val


def _default_project_root() -> Path:
    load_dotenv(Path.cwd() / ".env")
    raw = os.getenv("IACORRECT_ROOT")
    return Path(raw).expanduser().resolve() if raw else Path.cwd().resolve()


def _default_cache_dir() -> Path:
    env_cache = os.getenv("IACORRECT_CACHE_DIR")
    if env_cache:
        return Path(env_cache).expanduser().resolve()
    xdg_cache = os.getenv("XDG_CACHE_HOME")
    base_cache = Path(xdg_cache) if xdg_cache else Path.home() / ".cache"
    return (base_cache / "iacorrect" / "fastembed").expanduser().resolve()


def _env_int(name: str, default: int | None) -> int | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw)


#: Variables d'environnement legacy (sans préfixe) déjà signalées en dépréciation.
_legacy_env_warned: set[str] = set()


def _env_raw(name: str) -> str | None:
    """Lit ``IACORRECT_<name>``, avec repli sur l'ancien nom ``<name>`` (déprécié).

    E1 : toutes les variables d'environnement iacorrect sont préfixées
    ``IACORRECT_`` afin d'éviter toute collision avec l'environnement shell
    d'autres outils (``LLM_MODEL`` etc.). Les anciens noms sans préfixe restent
    acceptés pour la rétrocompatibilité mais déclenchent un warning de
    dépréciation (une seule fois par processus).
    """
    prefixed = os.getenv(f"IACORRECT_{name}")
    if prefixed is not None:
        return prefixed
    legacy = os.getenv(name)
    if legacy is not None and name not in _legacy_env_warned:
        _legacy_env_warned.add(name)
        import logging

        logging.getLogger(__name__).warning(
            "Variable d'environnement %s est dépréciée — utilisez IACORRECT_%s "
            "(rétrocompatibilité temporaire).",
            name,
            name,
        )
    return legacy


def _env(name: str, default: str) -> str:
    """``_env_raw`` avec défaut garanti non-None (champs ``str`` de Settings)."""
    value = _env_raw(name)
    return default if value is None else value


def _env_opt(name: str) -> str | None:
    """``_env_raw`` conservant ``None`` quand aucune des deux formes n'est définie."""
    return _env_raw(name)


def _toml_bool(ctx: str, sec: dict, key: str, default: bool) -> bool:
    """Lit une clé booléenne d'une section toml ; ``ValueError`` explicite sinon.

    TOML distingue nativement ``true``/``false`` des chaînes : une valeur non
    booléenne (``summarize = "vrai"``) est une erreur de configuration, pas un
    repli silencieux.
    """
    val = sec.get(key, default)
    if not isinstance(val, bool):
        raise ValueError(f"{ctx}.{key} : booléen attendu (true/false), reçu {val!r}")
    return val


def _toml_int(
    ctx: str,
    sec: dict,
    key: str,
    default: int,
    lo: int | None = None,
    hi: int | None = None,
) -> int:
    """Lit une clé entière d'une section toml, avec bornes optionnelles [lo, hi]."""
    val = sec.get(key, default)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{ctx}.{key} : entier attendu, reçu {val!r}")
    out = int(val)
    if lo is not None and out < lo:
        raise ValueError(f"{ctx}.{key} : valeur hors bornes [{lo}..{hi}] — reçu {out}")
    if hi is not None and out > hi:
        raise ValueError(f"{ctx}.{key} : valeur hors bornes [{lo}..{hi}] — reçu {out}")
    return out


def _toml_float(
    ctx: str,
    sec: dict,
    key: str,
    default: float | None,
    lo: float | None = None,
    hi: float | None = None,
) -> float | None:
    """Lit une clé flottante d'une section toml (``None`` accepté), bornes optionnelles."""
    val = sec.get(key, default)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{ctx}.{key} : nombre attendu, reçu {val!r}")
    out = float(val)
    if lo is not None and hi is not None and (out < lo or out > hi):
        raise ValueError(f"{ctx}.{key} : valeur hors bornes [{lo}..{hi}] — reçu {out}")
    if lo is not None and out < lo:
        raise ValueError(f"{ctx}.{key} : valeur minimale {lo} — reçu {out}")
    if hi is not None and out > hi:
        raise ValueError(f"{ctx}.{key} : valeur maximale {hi} — reçu {out}")
    return out


@dataclass
class Settings:
    """Central configuration for indexing, retrieval, and LLM analysis.

    Flat dataclass on purpose (single object threaded through every module).
    Sections below mirror the toml layout; resolution order is:
    CLI flags > iacorrect.toml > env vars > defaults (see ``from_toml`` for
    the toml-over-env precedence and ``cli._apply_cli_overrides`` for the
    CLI layer; multi-project two-stage resolution goes through
    ``WorkspaceConfig.settings_for_project``).
    """

    # --- Paths (resolved in __post_init__) ---
    project_root: Path = field(default_factory=_default_project_root)
    repo_dir: Path = None  # type: ignore[assignment]
    db_path: Path = None  # type: ignore[assignment]
    cache_dir: Path = None  # type: ignore[assignment]

    # --- LLM (analysis + class summaries) ---
    llm_base_url: str = field(
        default_factory=lambda: _env("LLM_BASE_URL", "http://localhost:11434/v1")
    )
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "qwen4:32b"))
    summary_llm_base_url: str = field(
        default_factory=lambda: _env(
            "SUMMARY_LLM_BASE_URL", _env("LLM_BASE_URL", "http://localhost:11434/v1")
        )
    )
    summary_llm_model: str = field(
        default_factory=lambda: _env("SUMMARY_LLM_MODEL", "qwen2.5-coder:7b")
    )
    summary_workers: int = field(default_factory=lambda: int(_env("SUMMARY_WORKERS", "4")))

    # --- Embeddings ---
    embedding_model: str = field(
        default_factory=lambda: _env("EMBEDDING_MODEL", "jinaai/jina-embeddings-v2-base-code")
    )
    # OpenAI-compatible embeddings server (e.g. llama.cpp Vulkan GPU). When set,
    # embeddings run remotely instead of fastembed on CPU.
    embedding_url: str | None = field(default_factory=lambda: _env_opt("EMBEDDING_URL") or None)
    embedding_dim: int = 768

    # --- Indexing limits & memory guard ---
    max_file_bytes: int = 1_000_000
    max_cochange_files: int = 15
    max_ram_mb: int | None = field(default_factory=lambda: _env_int("IACORRECT_MAX_RAM_MB", None))
    max_ram_percent: float = field(
        default_factory=lambda: float(os.getenv("IACORRECT_MAX_RAM_PERCENT", "70.0"))
    )
    min_free_ram_mb: int = field(
        default_factory=lambda: int(os.getenv("IACORRECT_MIN_FREE_RAM_MB", "1024"))
    )
    embed_batch_size: int = field(
        default_factory=lambda: max(1, int(os.getenv("IACORRECT_EMBED_BATCH_SIZE", "16")))
    )
    index_batch_files: int = field(
        default_factory=lambda: max(1, int(os.getenv("IACORRECT_INDEX_BATCH_FILES", "100")))
    )

    # --- Réglages persistants des sous-commandes (iacorrect.toml) ---
    # Chaque drapeau CLI de réglage a ici son équivalent toml
    # ([index] / [search] / [analyze] / [query]) : plus besoin de tout
    # réécrire à chaque commande. Priorité : drapeau CLI > toml > défaut.
    # Les drapeaux purement opérationnels (--full, --force-reembed, --json)
    # restent volontairement CLI-only (action unique, non réglable).
    index_summarize: bool = False
    index_max_summaries: int = 60
    index_generate_commit_messages: bool = False
    index_max_commit_messages: int = 100
    index_assume_yes: bool = False
    search_mode: str = "hybrid_graph"
    search_top: int = 10
    search_scope: str | None = None
    search_min_sim: float | None = None
    #: Seuils de score de recherche (``[search].min_score`` / ``max_score``) :
    #: fenêtre valide sur le score **final** des résultats (post-fusion RRF le
    #: cas échéant). L'échelle dépend du mode (RRF ≈ 0.02-0.05, autres modes
    #: plus larges) — ``None`` = pas de seuil (défaut).
    search_min_score: float | None = None
    search_max_score: float | None = None
    search_include_tests: bool = False
    search_include_docs: bool = False
    #: Défaut : la recherche ne réindexe PAS (E1) — ``--reindex`` force une
    #: ponctuelle ; ``[search].no_reindex = false`` rétablit l'auto-réindexation.
    search_no_reindex: bool = True
    analyze_top: int = 12
    analyze_max_tool_turns: int = 3
    query_max_rows: int = 100

    # --- Documentation externe (toml [docs], lot F) ---
    #: Corpus documentaires additionnels (**tout format** : guides Markdown
    #: avec frontmatter, projet de code, .rst/.adoc, texte brut…), indexés en
    #: **lecture seule** dans leur propre base (``<dossier de l'index>/corpus/
    #: <slug>.db``), jamais dans le corpus lui-même. ``paths`` : répertoires
    #: déclarés (chemins résolus).
    docs_enabled: bool = False
    docs_paths: tuple[Path, ...] = ()
    #: Repli texte brut (lot F) : indexe aussi les fichiers **sans extension
    #: connue** dans un corpus (aucun format n'est silencieusement ignoré).
    #: Mis à ``True`` par :func:`iacorrect.docs.corpus.index_corpus` ;
    #: l'indexation d'un projet de code reste stricte (défaut : ``False``).
    allow_generic_text: bool = False

    # --- File discovery exclusions ---
    # Default exclusions are owned per language by the extractors (build artifacts)
    # plus a tooling layer (VCS, editors, caches, binaries); user config only adds
    # on top of these defaults (never removes).
    excluded_dirs: frozenset[str] = field(default_factory=default_excluded_dirs)
    exclude_patterns: tuple[str, ...] = ()
    excluded_extensions: frozenset[str] = field(default_factory=default_excluded_extensions)

    # --- VCS ---
    # Backend declared in configuration (toml [projects.*].vcs): "auto", "git" or "svn".
    # Detection always wins, but a mismatch is logged as a warning (consistency check).
    expected_vcs: str = "auto"

    def __post_init__(self) -> None:
        self.project_root = Path(self.project_root).expanduser().resolve()
        load_dotenv(self.project_root / ".env")

        if self.repo_dir is None:
            env_repo = os.getenv("IACORRECT_REPO_DIR")
            self.repo_dir = Path(env_repo) if env_repo else self.project_root
        self.repo_dir = Path(self.repo_dir).expanduser().resolve()

        if self.db_path is None:
            env_db = os.getenv("IACORRECT_DB_PATH")
            self.db_path = Path(env_db) if env_db else self.project_root / ".iacorrect" / "index.db"
        self.db_path = Path(self.db_path).expanduser().resolve()

        if self.cache_dir is None:
            self.cache_dir = _default_cache_dir()
        self.cache_dir = Path(self.cache_dir).expanduser().resolve()

    @classmethod
    def from_toml(cls, toml_path: Path | None = None, repo_hint: Path | None = None) -> Settings:
        """Load unified Settings from .env + iacorrect.toml (if present).

        Toml resolution order (first existing file wins) :
        1. ``toml_path`` (CLI ``--config``),
        2. ``IACORRECT_CONFIG`` environment variable,
        3. ``repo_hint/iacorrect.toml`` — the toml living next to the target
           repository (CLI ``--repo``) : this is what makes ``iacorrect
           search --repo /path/to/other-repo`` honour that repo's config
           (embeddings GPU, projects, …) instead of silently falling back to
           CWD defaults,
        4. ``root/iacorrect.toml`` (CWD or ``IACORRECT_ROOT``).
        """
        root = _default_project_root()
        load_dotenv((repo_hint if repo_hint is not None else root) / ".env")
        candidate = toml_path
        env_config = os.getenv("IACORRECT_CONFIG")
        if candidate is None and env_config:
            candidate = Path(env_config)
        if candidate is None and repo_hint is not None:
            candidate = repo_hint / "iacorrect.toml"
        if candidate is None:
            candidate = root / "iacorrect.toml"
        if candidate.is_file():
            ws = WorkspaceConfig.from_toml(candidate)
            if len(ws.projects) == 1:
                only_proj = next(iter(ws.projects.values()))
                if only_proj.path.resolve() == ws.root_dir.resolve():
                    return ws.settings_for_project(only_proj.name)
            return cls(
                project_root=ws.root_dir,
                cache_dir=ws.cache_dir,
                llm_base_url=ws.llm_base_url,
                llm_model=ws.llm_model,
                summary_llm_base_url=ws.summary_llm_base_url,
                summary_llm_model=ws.summary_llm_model,
                summary_workers=ws.summary_workers,
                embedding_model=ws.embedding_model,
                embedding_url=ws.embedding_url,
                max_ram_mb=ws.max_ram_mb,
                max_ram_percent=ws.max_ram_percent,
                min_free_ram_mb=ws.min_free_ram_mb,
                embed_batch_size=ws.embed_batch_size,
                index_batch_files=ws.index_batch_files,
                excluded_dirs=ws.excluded_dirs,
                exclude_patterns=ws.exclude_patterns,
                max_cochange_files=ws.max_cochange_files,
                index_summarize=ws.index_summarize,
                index_max_summaries=ws.index_max_summaries,
                index_generate_commit_messages=ws.index_generate_commit_messages,
                index_max_commit_messages=ws.index_max_commit_messages,
                index_assume_yes=ws.index_assume_yes,
                search_mode=ws.search_mode,
                search_top=ws.search_top,
                search_scope=ws.search_scope,
                search_min_sim=ws.search_min_sim,
                search_min_score=ws.search_min_score,
                search_max_score=ws.search_max_score,
                search_include_tests=ws.search_include_tests,
                search_include_docs=ws.search_include_docs,
                search_no_reindex=ws.search_no_reindex,
                analyze_top=ws.analyze_top,
                analyze_max_tool_turns=ws.analyze_max_tool_turns,
                query_max_rows=ws.query_max_rows,
                docs_enabled=ws.docs_enabled,
                docs_paths=ws.docs_paths,
            )
        return cls()


def effective_embedding_model(settings: Settings) -> str:
    """Embedding model identity as persisted in index metadata (``embedding_model``).

    When a remote embeddings server is configured, the server URL defines the
    vector space: the identity becomes ``remote:<url>`` so switching between a
    local and a remote backend (or between servers) forces a full rebuild
    instead of silently mixing vector spaces of the same dimension (e.g. jina
    and nomic are both 768-dim).

    P1-4 : the auto-detected GPU server (see
    :func:`iacorrect.embeddings.detect_gpu_embedding_url`) counts as a
    configured URL — the identity must match what :func:`make_embedder`
    actually used, otherwise the coherence guards would compare divergent
    identities. Imported lazily to keep this module import-light.
    """
    from iacorrect.embeddings import resolve_embedding_url

    url = resolve_embedding_url(settings.embedding_url)
    if url:
        return f"remote:{url.rstrip('/')}"
    return settings.embedding_model


@dataclass
class ProjectConfig:
    """Configuration for a single repository inside a workspace."""

    name: str
    path: Path
    vcs: str = "auto"
    depends_on: list[str] = field(default_factory=list)
    description: str = ""
    db_path: Path | None = None


@dataclass
class WorkspaceConfig:
    """Multi-project workspace configuration loaded from iacorrect.toml."""

    root_dir: Path
    data_dir: Path
    cache_dir: Path
    llm_base_url: str
    llm_model: str
    embedding_model: str
    embedding_url: str | None = None
    summary_llm_base_url: str = "http://localhost:11434/v1"
    summary_llm_model: str = "qwen2.5-coder:7b"
    summary_workers: int = 4
    max_ram_mb: int | None = None
    max_ram_percent: float = 70.0
    min_free_ram_mb: int = 1024
    embed_batch_size: int = 16
    index_batch_files: int = 100
    excluded_dirs: frozenset[str] = field(default_factory=default_excluded_dirs)
    exclude_patterns: tuple[str, ...] = ()
    # Réglages persistants des sous-commandes (sections [index]/[search]/
    # [analyze]/[query]) — répercutés dans Settings par settings_for_project.
    max_cochange_files: int = 15
    index_summarize: bool = False
    index_max_summaries: int = 60
    index_generate_commit_messages: bool = False
    index_max_commit_messages: int = 100
    index_assume_yes: bool = False
    search_mode: str = "hybrid_graph"
    search_top: int = 10
    search_scope: str | None = None
    search_min_sim: float | None = None
    search_min_score: float | None = None
    search_max_score: float | None = None
    search_include_tests: bool = False
    search_include_docs: bool = False
    search_no_reindex: bool = True
    analyze_top: int = 12
    analyze_max_tool_turns: int = 3
    query_max_rows: int = 100
    #: Documentation externe (section [docs]) — répercuté dans Settings.
    docs_enabled: bool = False
    docs_paths: tuple[Path, ...] = ()
    projects: dict[str, ProjectConfig] = field(default_factory=dict)
    #: URL-3 : profils d'inférence nommés ``[profiles.<nom>]`` (clés : url,
    #: model, embedding, embedding_url, summary_url, summary_model).
    #: Appliqués par ``cli.support._apply_profile`` sous les drapeaux CLI.
    profiles: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def from_toml(cls, toml_path: Path) -> WorkspaceConfig:
        """Load workspace configuration from a TOML file."""
        resolved_toml = toml_path.expanduser().resolve()
        root_dir = resolved_toml.parent
        load_dotenv(root_dir / ".env")

        data = tomllib.loads(resolved_toml.read_text(encoding="utf-8"))
        if not data:
            # Empty (or comments-only) config parses fine but defines nothing:
            # surface it instead of silently falling back to defaults.
            print(
                f"[IaCorrect] ⚠ Fichier de configuration vide : {resolved_toml}\n"
                "  Aucun projet défini : --project échouera et --all ne listera rien.\n"
                "  Exemple :\n"
                "    [projects.mon_projet]\n"
                '    path = "D:/chemin/vers/projet"',
                file=sys.stderr,
            )
        llm_sec = data.get("llm") or {}
        emb_sec = data.get("embeddings") or {}
        storage_sec = data.get("storage") or {}
        mem_sec = data.get("memory") or {}
        index_sec = data.get("index") or {}

        raw_data_dir = storage_sec.get("data_dir") or "./data"
        data_dir = Path(raw_data_dir).expanduser()
        if not data_dir.is_absolute():
            data_dir = (root_dir / data_dir).resolve()
        else:
            data_dir = data_dir.resolve()

        raw_cache = storage_sec.get("cache_dir") or os.getenv("IACORRECT_CACHE_DIR")
        if raw_cache:
            cache_dir = Path(raw_cache).expanduser()
            if not cache_dir.is_absolute():
                cache_dir = (root_dir / cache_dir).resolve()
            else:
                cache_dir = cache_dir.resolve()
        else:
            cache_dir = _default_cache_dir()

        llm_base_url = str(
            llm_sec.get("base_url") or _env("LLM_BASE_URL", "http://localhost:11434/v1")
        )
        llm_model = str(llm_sec.get("model") or _env("LLM_MODEL", "qwen4:32b"))
        summary_llm_base_url = str(
            llm_sec.get("summary_base_url") or _env("SUMMARY_LLM_BASE_URL", llm_base_url)
        )
        summary_llm_model = str(
            llm_sec.get("summary_model") or _env("SUMMARY_LLM_MODEL", "qwen2.5-coder:7b")
        )
        summary_workers = int(llm_sec.get("summary_workers") or _env("SUMMARY_WORKERS", "4"))
        embedding_model = str(
            emb_sec.get("model") or _env("EMBEDDING_MODEL", "jinaai/jina-embeddings-v2-base-code")
        )
        raw_emb_url = str(emb_sec.get("base_url") or _env_opt("EMBEDDING_URL") or "")
        if raw_emb_url == "same":
            # URL-2 : « même serveur d'inférence » — on sonde /v1/embeddings
            # sur le serveur LLM résolu ; si supporté, l'embedding URL se
            # remplit automatiquement, sinon warning + repli auto-détection/CPU.
            from iacorrect.embeddings import probe_embeddings_endpoint

            if probe_embeddings_endpoint(llm_base_url):
                embedding_url = llm_base_url
            else:
                print(
                    f'[IaCorrect] ⚠ [embeddings] base_url = "same" : le serveur LLM '
                    f"({llm_base_url}) n'expose pas /v1/embeddings — repli sur "
                    "l'auto-détection GPU / CPU fastembed.",
                    file=sys.stderr,
                )
                embedding_url = None
        else:
            embedding_url = raw_emb_url or None
        raw_max_ram = mem_sec.get("max_ram_mb")
        max_ram_mb = (
            int(raw_max_ram) if raw_max_ram is not None else _env_int("IACORRECT_MAX_RAM_MB", None)
        )
        raw_max_ram_percent = mem_sec.get("max_ram_percent")
        max_ram_percent = float(
            raw_max_ram_percent
            if raw_max_ram_percent is not None
            else os.getenv("IACORRECT_MAX_RAM_PERCENT", "70.0")
        )
        raw_min_free_ram_mb = mem_sec.get("min_free_ram_mb")
        min_free_ram_mb = int(
            raw_min_free_ram_mb
            if raw_min_free_ram_mb is not None
            else os.getenv("IACORRECT_MIN_FREE_RAM_MB", "1024")
        )
        raw_embed_batch_size = mem_sec.get("embed_batch_size")
        embed_batch_size = max(
            1,
            int(
                raw_embed_batch_size
                if raw_embed_batch_size is not None
                else os.getenv("IACORRECT_EMBED_BATCH_SIZE", "16")
            ),
        )
        raw_index_batch_files = mem_sec.get("index_batch_files")
        index_batch_files = max(
            1,
            int(
                raw_index_batch_files
                if raw_index_batch_files is not None
                else os.getenv("IACORRECT_INDEX_BATCH_FILES", "100")
            ),
        )

        extra_excl_dirs = {
            str(d).strip() for d in (index_sec.get("exclude_dirs") or []) if str(d).strip()
        }
        excluded_dirs = default_excluded_dirs() | frozenset(extra_excl_dirs)
        exclude_patterns = tuple(
            str(p).strip() for p in (index_sec.get("exclude_patterns") or []) if str(p).strip()
        )

        # --- Réglages persistants (extensions [index] + [search]/[analyze]/[query]) ---
        max_cochange_files = _toml_int("[index]", index_sec, "max_cochange_files", 15, 1, None)
        index_summarize = _toml_bool("[index]", index_sec, "summarize", False)
        index_max_summaries = _toml_int("[index]", index_sec, "max_summaries", 60, 0, 100000)
        index_generate_commit_messages = _toml_bool(
            "[index]", index_sec, "generate_commit_messages", False
        )
        index_max_commit_messages = _toml_int(
            "[index]", index_sec, "max_commit_messages", 100, 0, 100000
        )
        index_assume_yes = _toml_bool("[index]", index_sec, "assume_yes", False)

        search_sec = data.get("search") or {}
        search_mode = str(search_sec.get("mode") or "hybrid_graph")
        if search_mode not in _SEARCH_MODES:
            raise ValueError(
                f"[search].mode : valeur invalide {search_mode!r} — attendu parmi "
                f"{', '.join(sorted(_SEARCH_MODES))}"
            )
        search_top = _toml_int("[search]", search_sec, "top", 10, 1, 200)
        raw_scope = search_sec.get("scope")
        search_scope = str(raw_scope).strip() or None if raw_scope is not None else None
        search_min_sim = _toml_float("[search]", search_sec, "min_sim", None, 0.0, 1.0)
        search_min_score = _toml_float("[search]", search_sec, "min_score", None, 0.0)
        search_max_score = _toml_float("[search]", search_sec, "max_score", None, 0.0)
        if (
            search_min_score is not None
            and search_max_score is not None
            and search_min_score > search_max_score
        ):
            raise ValueError(
                f"[search] : min_score ({search_min_score}) ne peut pas dépasser "
                f"max_score ({search_max_score})"
            )
        search_include_tests = _toml_bool("[search]", search_sec, "include_tests", False)
        search_include_docs = _toml_bool("[search]", search_sec, "include_docs", False)
        search_no_reindex = _toml_bool("[search]", search_sec, "no_reindex", True)

        analyze_sec = data.get("analyze") or {}
        analyze_top = _toml_int("[analyze]", analyze_sec, "top", 12, 1, 200)
        analyze_max_tool_turns = _toml_int("[analyze]", analyze_sec, "max_tool_turns", 3, 1, 20)

        query_sec = data.get("query") or {}
        query_max_rows = _toml_int("[query]", query_sec, "max_rows", 100, 0, None)

        # Lot F : documentation externe (corpus en lecture seule, tout format).
        docs_sec = data.get("docs") or {}
        docs_enabled = _toml_bool("[docs]", docs_sec, "enabled", False)
        raw_docs_paths = docs_sec.get("paths") or []
        if not isinstance(raw_docs_paths, list):
            raise ValueError("[docs].paths : liste de répertoires attendue")
        docs_paths: list[Path] = []
        for raw_doc in raw_docs_paths:
            doc_p = Path(str(raw_doc)).expanduser()
            docs_paths.append(
                doc_p.resolve() if doc_p.is_absolute() else (root_dir / doc_p).resolve()
            )
        projects: dict[str, ProjectConfig] = {}
        for name, pdata in (data.get("projects") or {}).items():
            if "path" not in pdata:
                # KeyError brut会变成 traceback utilisateur : ValueError claire,
                # message d'aide cohérent avec `config validate` (E4).
                raise ValueError(
                    f"Project '{name}': missing required key 'path' "
                    f'(example: [projects.{name}]\n  path = "./mon-repo")'
                )
            raw_path = Path(str(pdata["path"])).expanduser()
            proj_path = (
                raw_path.resolve() if raw_path.is_absolute() else (root_dir / raw_path).resolve()
            )

            raw_db = pdata.get("db_path")
            if raw_db:
                p_db = Path(str(raw_db)).expanduser()
                proj_db = p_db.resolve() if p_db.is_absolute() else (root_dir / p_db).resolve()
            else:
                proj_db = (data_dir / f"{name}.db").resolve()

            raw_vcs = str(pdata.get("vcs") or "auto")
            if raw_vcs not in {"auto", *BACKENDS}:
                raise ValueError(
                    f"Project '{name}': vcs must be one of "
                    f"{sorted({'auto', *BACKENDS})}, got {raw_vcs!r}"
                )

            projects[name] = ProjectConfig(
                name=name,
                path=proj_path,
                vcs=raw_vcs,
                depends_on=list(pdata.get("depends_on") or []),
                description=str(pdata.get("description") or ""),
                db_path=proj_db,
            )

        profiles: dict[str, dict[str, str]] = {}
        for pname, pdata in (data.get("profiles") or {}).items():
            if not isinstance(pdata, dict):
                raise ValueError(
                    f"Profile '{pname}': expected a table "
                    f'(example: [profiles.{pname}]\n  url = "http://localhost:8090/v1")'
                )
            profiles[str(pname)] = {str(k): str(v) for k, v in pdata.items()}

        return cls(
            root_dir=root_dir,
            data_dir=data_dir,
            cache_dir=cache_dir,
            llm_base_url=llm_base_url,
            llm_model=llm_model,
            summary_llm_base_url=summary_llm_base_url,
            summary_llm_model=summary_llm_model,
            summary_workers=summary_workers,
            embedding_model=embedding_model,
            embedding_url=embedding_url,
            max_ram_mb=max_ram_mb,
            max_ram_percent=max_ram_percent,
            min_free_ram_mb=min_free_ram_mb,
            embed_batch_size=embed_batch_size,
            index_batch_files=index_batch_files,
            excluded_dirs=excluded_dirs,
            exclude_patterns=exclude_patterns,
            max_cochange_files=max_cochange_files,
            index_summarize=index_summarize,
            index_max_summaries=index_max_summaries,
            index_generate_commit_messages=index_generate_commit_messages,
            index_max_commit_messages=index_max_commit_messages,
            index_assume_yes=index_assume_yes,
            search_mode=search_mode,
            search_top=search_top,
            search_scope=search_scope,
            search_min_sim=search_min_sim,
            search_min_score=search_min_score,
            search_max_score=search_max_score,
            search_include_tests=search_include_tests,
            search_include_docs=search_include_docs,
            search_no_reindex=search_no_reindex,
            analyze_top=analyze_top,
            analyze_max_tool_turns=analyze_max_tool_turns,
            query_max_rows=query_max_rows,
            docs_enabled=docs_enabled,
            docs_paths=tuple(docs_paths),
            projects=projects,
            profiles=profiles,
        )

    def resolve_project_chain(self, project_name: str) -> list[ProjectConfig]:
        """Return [primary, *transitive_deps] in topological order, raising ValueError on missing project or cycle."""
        if project_name not in self.projects:
            raise ValueError(f"Unknown project: '{project_name}'")

        ordered: list[ProjectConfig] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(name: str) -> None:
            if name in visiting:
                raise ValueError(f"Cyclic dependency detected involving '{name}'")
            if name in visited:
                return
            if name not in self.projects:
                raise ValueError(f"Missing dependency project: '{name}'")
            visiting.add(name)
            proj = self.projects[name]
            ordered.append(proj)
            for dep in proj.depends_on:
                dfs(dep)
            visiting.remove(name)
            visited.add(name)

        dfs(project_name)
        return ordered

    def settings_for_project(self, project_name: str, respect_db_env: bool = True) -> Settings:
        """Create a Settings instance configured for a specific project.

        Priority for the database path: IACORRECT_DB_PATH env var (when
        respect_db_env) > [projects.*].db_path in toml > <data_dir>/<name>.db.
        Multi-project callers (--all, --with-deps) pass respect_db_env=False
        since a single env var cannot address several indexes.
        """
        if project_name not in self.projects:
            raise ValueError(f"Unknown project: '{project_name}'")
        proj = self.projects[project_name]
        db = proj.db_path or (self.data_dir / f"{proj.name}.db")
        env_db = os.getenv("IACORRECT_DB_PATH") if respect_db_env else None
        if env_db:
            db = Path(env_db).expanduser()
        return Settings(
            project_root=self.root_dir,
            repo_dir=proj.path,
            db_path=db,
            cache_dir=self.cache_dir,
            llm_base_url=self.llm_base_url,
            llm_model=self.llm_model,
            summary_llm_base_url=self.summary_llm_base_url,
            summary_llm_model=self.summary_llm_model,
            summary_workers=self.summary_workers,
            embedding_model=self.embedding_model,
            embedding_url=self.embedding_url,
            max_ram_mb=self.max_ram_mb,
            max_ram_percent=self.max_ram_percent,
            min_free_ram_mb=self.min_free_ram_mb,
            embed_batch_size=self.embed_batch_size,
            index_batch_files=self.index_batch_files,
            excluded_dirs=self.excluded_dirs,
            exclude_patterns=self.exclude_patterns,
            expected_vcs=proj.vcs,
            max_cochange_files=self.max_cochange_files,
            index_summarize=self.index_summarize,
            index_max_summaries=self.index_max_summaries,
            index_generate_commit_messages=self.index_generate_commit_messages,
            index_max_commit_messages=self.index_max_commit_messages,
            index_assume_yes=self.index_assume_yes,
            search_mode=self.search_mode,
            search_top=self.search_top,
            search_scope=self.search_scope,
            search_min_sim=self.search_min_sim,
            search_min_score=self.search_min_score,
            search_max_score=self.search_max_score,
            search_include_tests=self.search_include_tests,
            search_include_docs=self.search_include_docs,
            search_no_reindex=self.search_no_reindex,
            analyze_top=self.analyze_top,
            analyze_max_tool_turns=self.analyze_max_tool_turns,
            query_max_rows=self.query_max_rows,
            docs_enabled=self.docs_enabled,
            docs_paths=self.docs_paths,
        )
