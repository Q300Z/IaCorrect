"""Façade publique de la CLI (P2-5) — surface strictement inchangée.

L'ancien monolithe ``iacorrect/cli.py`` (~2 400 lignes) est découpé en
sous-modules (``errors``, ``support``, ``options``, ``parsers``,
``config_cmd``, ``doctor_cmd``, ``commands``, ``app``). Ce paquet réexporte
l'intégralité de l'ancienne surface : point d'entrée ``main``, helpers,
exceptions et noms ``iacorrect.*`` d'origine — y compris ceux monkeypatchés
par les tests (``make_embedder``, ``analyze_issue``, ``_require_index``,
``_dispatch``), résolus via le paquet au moment de l'appel.
"""

from iacorrect.analyzer import analyze_issue
from iacorrect.benchmark import run_benchmark
from iacorrect.compare import run_comparison
from iacorrect.completion import SHELLS, render_completion
from iacorrect.config import Settings, WorkspaceConfig, effective_embedding_model
from iacorrect.db import IndexLockedError, connect
from iacorrect.embeddings import (
    detect_gpu_embedding_url,
    make_embedder,
    probe_embedding_server,
)
from iacorrect.index_lock import IndexRunBusyError, IndexRunLock
from iacorrect.indexer import (
    EmbeddingModelMismatchError,
    get_stats,
    index_repository,
)
from iacorrect.memory_guard import MemoryGuard, MemoryLimitExceeded
from iacorrect.protocols import EmbedderProtocol
from iacorrect.retriever import HybridRetriever, RetrievalHit, annotate_staleness
from iacorrect.workspace import WorkspaceRetriever

from .app import main
from .commands import (
    COMMANDS,
    _dispatch,
    _handle_analyze,
    _handle_benchmark,
    _handle_compare,
    _handle_completion,
    _handle_config,
    _handle_doctor,
    _handle_index,
    _handle_query,
    _handle_search,
    _handle_stats,
)
from .config_cmd import (
    _INIT_TOML_TEMPLATE,
    _cmd_config_init,
    _cmd_config_show,
    _cmd_config_validate,
)
from .doctor_cmd import _cmd_doctor
from .errors import CliError, IndexMissingError, ShutdownRequested
from .options import _bounded_float, _bounded_int, _http_url, make_common_options
from .parsers import _HELP_ALL_NOTE, _version_string, build_parser
from .support import (
    _ADV_INFERENCE_FLAGS,
    _CONFIG_QUERY_TERMS,
    _DOC_QUERY_TERMS,
    _LEGACY_ENV_MAP,
    _LOW_RELEVANCE_SIM,
    _TEST_QUERY_TERMS,
    _apply_analyze_overrides,
    _apply_cli_overrides,
    _apply_memory_overrides,
    _apply_search_overrides,
    _assert_index_embedding_matches,
    _collect_iacorrect_env,
    _confirm_summarize_parallel,
    _ensure_default_toml,
    _explain_config_source,
    _force_utf8_stdio,
    _format_cell,
    _git_head,
    _install_signal_handlers,
    _interrupt_hint,
    _is_low_relevance,
    _load_workspace,
    _maybe_hint_widen_roles,
    _maybe_start_gpu_sidecar,
    _open_readonly,
    _path_role_hint,
    _read_raw_toml,
    _refresh_index_before_search,
    _require_index,
    _resolve_settings,
    _suggest_existing_indexes,
    _validate_target_paths,
    _warn_db_env_ignored,
    _warn_ignored_flags,
    _warn_index_repo_mismatch,
)

__all__ = [
    "COMMANDS",
    "SHELLS",
    "_ADV_INFERENCE_FLAGS",
    "_CONFIG_QUERY_TERMS",
    "_DOC_QUERY_TERMS",
    "_HELP_ALL_NOTE",
    "_INIT_TOML_TEMPLATE",
    "_LEGACY_ENV_MAP",
    "_LOW_RELEVANCE_SIM",
    "_TEST_QUERY_TERMS",
    "CliError",
    "EmbedderProtocol",
    "EmbeddingModelMismatchError",
    "HybridRetriever",
    "IndexLockedError",
    "IndexMissingError",
    "IndexRunBusyError",
    "IndexRunLock",
    "MemoryGuard",
    "MemoryLimitExceeded",
    "RetrievalHit",
    "Settings",
    "ShutdownRequested",
    "WorkspaceConfig",
    "WorkspaceRetriever",
    "_apply_analyze_overrides",
    "_apply_cli_overrides",
    "_apply_memory_overrides",
    "_apply_search_overrides",
    "_assert_index_embedding_matches",
    "_bounded_float",
    "_bounded_int",
    "_cmd_config_init",
    "_cmd_config_show",
    "_cmd_config_validate",
    "_cmd_doctor",
    "_collect_iacorrect_env",
    "_confirm_summarize_parallel",
    "_dispatch",
    "_ensure_default_toml",
    "_explain_config_source",
    "_force_utf8_stdio",
    "_format_cell",
    "_git_head",
    "_handle_analyze",
    "_handle_benchmark",
    "_handle_compare",
    "_handle_completion",
    "_handle_config",
    "_handle_doctor",
    "_handle_index",
    "_handle_query",
    "_handle_search",
    "_handle_stats",
    "_http_url",
    "_install_signal_handlers",
    "_interrupt_hint",
    "_is_low_relevance",
    "_load_workspace",
    "_maybe_hint_widen_roles",
    "_maybe_start_gpu_sidecar",
    "_open_readonly",
    "_path_role_hint",
    "_read_raw_toml",
    "_refresh_index_before_search",
    "_require_index",
    "_resolve_settings",
    "_suggest_existing_indexes",
    "_validate_target_paths",
    "_version_string",
    "_warn_db_env_ignored",
    "_warn_ignored_flags",
    "_warn_index_repo_mismatch",
    "analyze_issue",
    "annotate_staleness",
    "build_parser",
    "connect",
    "detect_gpu_embedding_url",
    "effective_embedding_model",
    "get_stats",
    "index_repository",
    "main",
    "make_common_options",
    "make_embedder",
    "probe_embedding_server",
    "render_completion",
    "run_benchmark",
    "run_comparison",
]
