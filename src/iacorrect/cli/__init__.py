"""Façade publique de la CLI (P2-5) — surface strictement inchangée.

L'ancien monolithe ``iacorrect/cli.py`` (~2 400 lignes) est découpé en
sous-modules (``errors``, ``support``, ``options``, ``parsers``,
``config_cmd``, ``doctor_cmd``, ``commands``, ``app``). Ce paquet réexporte
l'intégralité de l'ancienne surface : point d'entrée ``main``, helpers,
exceptions et noms ``iacorrect.*`` d'origine — y compris ceux monkeypatchés
par les tests (``make_embedder``, ``analyze_issue``, ``_require_index``,
``_dispatch``), résolus via le paquet au moment de l'appel.

Chargement **paresseux** depuis 2026-12-21 (PEP 562 ``__getattr__``) :
``--help`` ou une commande qui n'en a pas besoin ne paie plus l'import de
toute la pile (analyzer, benchmark, indexer, retriever…) — goulot de
démarrage de la CLI mesuré ~450 ms, dominé par ``fastembed`` (~230 ms,
désormais aussi différé dans ``embeddings.py``). Chaque nom est mémoïsé
dans les globals du module au premier accès ; le monkeypatching sur le
paquet (``mock.patch("iacorrect.cli.X", ...)``) fonctionne toujours :
``setattr`` remplace l'attribut mémoïsé, et ``commands.py`` lit via
``pkg.X`` au moment de l'appel.
"""

from __future__ import annotations

import importlib
from typing import Any

#: name → (module, attribut) — résolu paresseusement par ``__getattr__``.
_LAZY: dict[str, tuple[str, str]] = {
    # --- iacorrect.* (surface d'origine) ---
    "analyze_issue": ("iacorrect.analyzer", "analyze_issue"),
    "run_benchmark": ("iacorrect.benchmark", "run_benchmark"),
    "run_comparison": ("iacorrect.compare", "run_comparison"),
    "SHELLS": ("iacorrect.completion", "SHELLS"),
    "render_completion": ("iacorrect.completion", "render_completion"),
    "Settings": ("iacorrect.config", "Settings"),
    "WorkspaceConfig": ("iacorrect.config", "WorkspaceConfig"),
    "effective_embedding_model": ("iacorrect.config", "effective_embedding_model"),
    "IndexLockedError": ("iacorrect.db", "IndexLockedError"),
    "connect": ("iacorrect.db", "connect"),
    "detect_gpu_embedding_url": ("iacorrect.embeddings", "detect_gpu_embedding_url"),
    "make_embedder": ("iacorrect.embeddings", "make_embedder"),
    "probe_embedding_server": ("iacorrect.embeddings", "probe_embedding_server"),
    "IndexRunBusyError": ("iacorrect.index_lock", "IndexRunBusyError"),
    "IndexRunLock": ("iacorrect.index_lock", "IndexRunLock"),
    "EmbeddingModelMismatchError": ("iacorrect.indexer", "EmbeddingModelMismatchError"),
    "get_stats": ("iacorrect.indexer", "get_stats"),
    "index_repository": ("iacorrect.indexer", "index_repository"),
    "MemoryGuard": ("iacorrect.memory_guard", "MemoryGuard"),
    "MemoryLimitExceeded": ("iacorrect.memory_guard", "MemoryLimitExceeded"),
    "EmbedderProtocol": ("iacorrect.protocols", "EmbedderProtocol"),
    "HybridRetriever": ("iacorrect.retriever", "HybridRetriever"),
    "RetrievalHit": ("iacorrect.retriever", "RetrievalHit"),
    "annotate_staleness": ("iacorrect.retriever", "annotate_staleness"),
    "WorkspaceRetriever": ("iacorrect.workspace", "WorkspaceRetriever"),
    # --- sous-modules de la CLI ---
    "main": ("iacorrect.cli.app", "main"),
    "COMMANDS": ("iacorrect.cli.commands", "COMMANDS"),
    "_dispatch": ("iacorrect.cli.commands", "_dispatch"),
    "_handle_analyze": ("iacorrect.cli.commands", "_handle_analyze"),
    "_handle_benchmark": ("iacorrect.cli.commands", "_handle_benchmark"),
    "_handle_compare": ("iacorrect.cli.commands", "_handle_compare"),
    "_handle_completion": ("iacorrect.cli.commands", "_handle_completion"),
    "_handle_config": ("iacorrect.cli.commands", "_handle_config"),
    "_handle_doctor": ("iacorrect.cli.commands", "_handle_doctor"),
    "_handle_index": ("iacorrect.cli.commands", "_handle_index"),
    "_handle_query": ("iacorrect.cli.commands", "_handle_query"),
    "_handle_search": ("iacorrect.cli.commands", "_handle_search"),
    "_handle_stats": ("iacorrect.cli.commands", "_handle_stats"),
    "_INIT_TOML_TEMPLATE": ("iacorrect.cli.config_cmd", "_INIT_TOML_TEMPLATE"),
    "_cmd_config_init": ("iacorrect.cli.config_cmd", "_cmd_config_init"),
    "_cmd_config_show": ("iacorrect.cli.config_cmd", "_cmd_config_show"),
    "_cmd_config_validate": ("iacorrect.cli.config_cmd", "_cmd_config_validate"),
    "_cmd_doctor": ("iacorrect.cli.doctor_cmd", "_cmd_doctor"),
    "CliError": ("iacorrect.cli.errors", "CliError"),
    "IndexMissingError": ("iacorrect.cli.errors", "IndexMissingError"),
    "ShutdownRequested": ("iacorrect.cli.errors", "ShutdownRequested"),
    "_bounded_float": ("iacorrect.cli.options", "_bounded_float"),
    "_bounded_int": ("iacorrect.cli.options", "_bounded_int"),
    "_http_url": ("iacorrect.cli.options", "_http_url"),
    "make_common_options": ("iacorrect.cli.options", "make_common_options"),
    "_HELP_ALL_NOTE": ("iacorrect.cli.parsers", "_HELP_ALL_NOTE"),
    "_version_string": ("iacorrect.cli.parsers", "_version_string"),
    "build_parser": ("iacorrect.cli.parsers", "build_parser"),
    "_ADV_INFERENCE_FLAGS": ("iacorrect.cli.support", "_ADV_INFERENCE_FLAGS"),
    "_DOC_QUERY_TERMS": ("iacorrect.cli.support", "_DOC_QUERY_TERMS"),
    "_LEGACY_ENV_MAP": ("iacorrect.cli.support", "_LEGACY_ENV_MAP"),
    "_LOW_RELEVANCE_SIM": ("iacorrect.cli.support", "_LOW_RELEVANCE_SIM"),
    "_TEST_QUERY_TERMS": ("iacorrect.cli.support", "_TEST_QUERY_TERMS"),
    "_apply_analyze_overrides": ("iacorrect.cli.support", "_apply_analyze_overrides"),
    "_apply_cli_overrides": ("iacorrect.cli.support", "_apply_cli_overrides"),
    "_apply_memory_overrides": ("iacorrect.cli.support", "_apply_memory_overrides"),
    "_apply_search_overrides": ("iacorrect.cli.support", "_apply_search_overrides"),
    "_assert_index_embedding_matches": ("iacorrect.cli.support", "_assert_index_embedding_matches"),
    "_collect_iacorrect_env": ("iacorrect.cli.support", "_collect_iacorrect_env"),
    "_confirm_summarize_parallel": ("iacorrect.cli.support", "_confirm_summarize_parallel"),
    "_ensure_default_toml": ("iacorrect.cli.support", "_ensure_default_toml"),
    "_explain_config_source": ("iacorrect.cli.support", "_explain_config_source"),
    "_force_utf8_stdio": ("iacorrect.cli._stdio", "_force_utf8_stdio"),
    "_format_cell": ("iacorrect.cli.support", "_format_cell"),
    "_git_head": ("iacorrect.cli.support", "_git_head"),
    "_install_signal_handlers": ("iacorrect.cli.support", "_install_signal_handlers"),
    "_interrupt_hint": ("iacorrect.cli.support", "_interrupt_hint"),
    "_is_low_relevance": ("iacorrect.cli.support", "_is_low_relevance"),
    "_load_workspace": ("iacorrect.cli.support", "_load_workspace"),
    "_maybe_hint_widen_roles": ("iacorrect.cli.support", "_maybe_hint_widen_roles"),
    "_maybe_start_gpu_sidecar": ("iacorrect.cli.support", "_maybe_start_gpu_sidecar"),
    "_open_readonly": ("iacorrect.cli.support", "_open_readonly"),
    "_path_role_hint": ("iacorrect.cli.support", "_path_role_hint"),
    "_read_raw_toml": ("iacorrect.cli.support", "_read_raw_toml"),
    "_refresh_index_before_search": ("iacorrect.cli.support", "_refresh_index_before_search"),
    "_require_index": ("iacorrect.cli.support", "_require_index"),
    "_resolve_settings": ("iacorrect.cli.support", "_resolve_settings"),
    "_suggest_existing_indexes": ("iacorrect.cli.support", "_suggest_existing_indexes"),
    "_validate_target_paths": ("iacorrect.cli.support", "_validate_target_paths"),
    "_warn_db_env_ignored": ("iacorrect.cli.support", "_warn_db_env_ignored"),
    "_warn_ignored_flags": ("iacorrect.cli.support", "_warn_ignored_flags"),
    "_warn_index_repo_mismatch": ("iacorrect.cli.support", "_warn_index_repo_mismatch"),
}


def __getattr__(name: str) -> Any:
    """Résolution paresseuse des noms réexportés (PEP 562).

    Le premier accès importe le module cible puis mémoïse la valeur dans les
    globals du paquet : les accès suivants (et le monkeypatching par
    ``setattr``) restent des lectures d'attribut directes.
    """
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    value = getattr(importlib.import_module(module_name), attr)
    globals()[name] = value  # mémoïsation
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))


__all__ = [
    "COMMANDS",
    "SHELLS",
    "_ADV_INFERENCE_FLAGS",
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