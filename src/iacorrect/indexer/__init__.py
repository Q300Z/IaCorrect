"""Façade du sous-paquet ``iacorrect.indexer``.

Interface historique conservée après le découpage en sous-modules (Lot B) :

- :mod:`iacorrect.indexer.errors` : exceptions partagées ;
- :mod:`iacorrect.indexer.scan` : énumération des fichiers (ignores Git/SVN,
  exclusions, fichiers supportés) ;
- :mod:`iacorrect.indexer.rebuild` : primitives du rebuild atomique ;
- :mod:`iacorrect.indexer.llm_phases` : phases LLM (messages de commit,
  résumés de classes) ;
- :mod:`iacorrect.indexer.pipeline` : orchestration (``index_repository``,
  jeu de modifications, lots de candidats, statistiques).

Ce module sert aussi d'**ancre de namespace** : les tests patchent
``iacorrect.indexer.<nom>`` (``make_embedder``, ``LLMClient``,
``_index_candidate_batches``, ``_load_svn_ignores``, ``subprocess``). Les
sous-modules qui invoquent ces noms passent par la façade (helper ``_ix()``)
pour que les patches soient visibles.
"""

import subprocess  # ancre : mock.patch.object(indexer.subprocess, "run", ...)

from iacorrect.embeddings import make_embedder
from iacorrect.llm import LLMClient

from . import errors, llm_phases, pipeline, rebuild, scan
from .errors import EmbeddingModelMismatchError
from .llm_phases import (
    EMBED_CONTEXT_VERSION,
    _build_summary_embed_text,
    _build_symbol_embed_text,
    _commit_message_material,
    _flush_summaries,
    _generate_class_summaries,
    _generate_missing_commit_messages,
    _sanitize_commit_message,
    _select_unsummarized_rows,
    _summarize_group,
    _sync_commit_messages,
)
from .pipeline import (
    _apply_co_changes,
    _BatchStats,
    _compute_change_set,
    _delete_file_data,
    _finalize_index,
    _index_candidate_batches,
    _index_with_atomic_swap,
    _open_index_db,
    _purge_deleted_and_stale,
    _run_index_pipeline,
    get_stats,
    get_storage_stats,
    index_repository,
)
from .rebuild import (
    _cleanup_stale_rebuilds,
    _discard_rebuild,  # re-export : interface historique du module
    _index_meta_snapshot,
    _preflight_full_rebuild,
    _quiesce_wal,
    _rebuild_tmp_path,
    _sqlite_sidecars,
    _swap_rebuilt_db,
)
from .scan import (
    _SVN_IGNORE_CACHE,
    _dir_excluded,
    _ensure_iacorrect_gitignored,
    _is_git_ignored,
    _is_minified_js,
    _is_supported_file,
    _is_svn_ignored,
    _load_svn_ignores,
    _matches_exclude_pattern,
    _parse_svn_propget_recursive,
    _walk_repo,
)

__all__ = [
    "EMBED_CONTEXT_VERSION",
    "_SVN_IGNORE_CACHE",
    "EmbeddingModelMismatchError",
    "LLMClient",
    "_BatchStats",
    "_apply_co_changes",
    "_build_summary_embed_text",
    "_build_symbol_embed_text",
    "_cleanup_stale_rebuilds",
    "_commit_message_material",
    "_compute_change_set",
    "_delete_file_data",
    "_dir_excluded",
    "_discard_rebuild",
    "_ensure_iacorrect_gitignored",
    "_finalize_index",
    "_flush_summaries",
    "_generate_class_summaries",
    "_generate_missing_commit_messages",
    "_index_candidate_batches",
    "_index_meta_snapshot",
    "_index_with_atomic_swap",
    "_is_git_ignored",
    "_is_minified_js",
    "_is_supported_file",
    "_is_svn_ignored",
    "_load_svn_ignores",
    "_matches_exclude_pattern",
    "_open_index_db",
    "_parse_svn_propget_recursive",
    "_preflight_full_rebuild",
    "_purge_deleted_and_stale",
    "_quiesce_wal",
    "_rebuild_tmp_path",
    "_run_index_pipeline",
    "_sanitize_commit_message",
    "_select_unsummarized_rows",
    "_sqlite_sidecars",
    "_summarize_group",
    "_swap_rebuilt_db",
    "_sync_commit_messages",
    "_walk_repo",
    "errors",
    "get_stats",
    "get_storage_stats",
    "index_repository",
    "llm_phases",
    "make_embedder",
    "pipeline",
    "rebuild",
    "scan",
    "subprocess",
]