"""Parser argparse racine et sous-commandes (P2-5).

Extrait de l'ancien ``iacorrect/cli.py`` : note d'aide globale, version, et
``build_parser``. Le bloc d'options communes est délégué au facteur
``options.make_common_options`` ; surface de flags strictement inchangée.
"""

from __future__ import annotations

import argparse

from iacorrect.completion import SHELLS

from .options import (
    _bounded_float,
    _bounded_int,
    _http_url,
    _nonneg_float,
    make_common_options,
)

_HELP_ALL_NOTE = (
    "Advanced options (LLM, embeddings, memory) and Debug flags are hidden "
    "from the default help; use --help-all to display them "
    "(e.g. `iacorrect search --help-all`)."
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

    P2-7 : les drapeaux de debug (``search --explain``) vivent dans un groupe
    « Debug » masqué du help par défaut, révélé par ``--help-all`` — même
    mécanisme SUPPRESS, zéro rupture sur la fonctionnalité.
    """

    common = make_common_options(full_help=full_help)

    def _debug_help(text: str) -> str:
        """P2-7 : help d'un drapeau debug, visible seulement en mode full_help."""
        return text if full_help else argparse.SUPPRESS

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
        default=None,
        help="Umbrella : active toutes les phases LLM optionnelles de l'index "
        "(résumés de fichiers + messages de commit LLM). Contrôle fin via le toml : "
        "[index].summarize (résumés seuls) / [index].generate_commit_messages "
        "(messages seuls) (default: false)",
    )
    p_idx.add_argument(
        "--max-summaries",
        type=_bounded_int(0, 100000, "--max-summaries"),
        default=None,
        help="Max classes to summarize (default: 60, toml : [index].max_summaries)",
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
        help="Ignore commits touching more than N files for co_changes "
        "(default: 15, toml : [index].max_cochange_files)",
    )
    p_idx.add_argument(
        "--generate-commit-messages",
        action="store_true",
        default=None,
        help=(
            "Draft messages with the LLM for commits whose VCS message is empty "
            "(from indexed file context only; stored with source='llm') "
            "(default: false, toml : [index].generate_commit_messages)"
        ),
    )
    p_idx.add_argument(
        "--max-commit-messages",
        type=_bounded_int(0, 100000, "--max-commit-messages"),
        default=None,
        help="Max empty-message commits to draft per run with --generate-commit-messages "
        "(0 = all, default: 100, toml : [index].max_commit_messages)",
    )
    p_idx.add_argument(
        "-y",
        "--yes",
        action="store_true",
        default=None,
        help="Skip interactive Ollama parallelization confirmation on --summarize "
        "(default: false, toml : [index].assume_yes)",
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
    p_stats.add_argument(
        "--storage",
        action="store_true",
        help="Add a storage breakdown (file sizes, per-table rows/bytes, free "
        "pages) — measurement tool for the int8 quantization decision (H5)",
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
        "--max-rows",
        type=int,
        default=None,
        help="Max rows to display (0 = unlimited, default 100, toml : [query].max_rows)",
    )

    # P2-10 : outils granulaires 100 % SQL (aucun embedder, aucun LLM) —
    # surface MCP OpenCode fine pour les agents (cf. tool-spec.json).
    p_find_refs = sub.add_parser(
        "find-references",
        parents=[common],
        help="Find exact references to a symbol (granular SQL tool, no embedder)",
    )
    p_find_refs.add_argument(
        "symbol", help='Symbol to locate (ex. : "login" or "UserService.login")'
    )
    p_find_refs.add_argument(
        "--limit", type=int, default=15, help="Max results (default 15)"
    )
    p_find_refs.add_argument("--json", action="store_true", help="Output results as JSON")

    p_find_impls = sub.add_parser(
        "find-implementations",
        parents=[common],
        help="Find classes/interfaces extending or implementing a type (granular SQL tool)",
    )
    p_find_impls.add_argument(
        "type_name", help='Type to search implementors for (ex. : "PaymentGateway")'
    )
    p_find_impls.add_argument(
        "--limit", type=int, default=12, help="Max results (default 12)"
    )
    p_find_impls.add_argument("--json", action="store_true", help="Output results as JSON")

    p_skeleton = sub.add_parser(
        "skeleton",
        parents=[common],
        help="Print the indexed class skeleton of a file (granular SQL tool)",
    )
    p_skeleton.add_argument(
        "file",
        help="File path relative to the indexed repository root (files.path column)",
    )
    p_skeleton.add_argument("--json", action="store_true", help="Output as JSON ({file, skeleton})")

    p_ui_strings = sub.add_parser(
        "ui-strings",
        parents=[common],
        help="Search indexed UI strings (labels, messages — granular SQL tool)",
    )
    p_ui_strings.add_argument("query", help="Keyword to look for in UI string text or key")
    p_ui_strings.add_argument(
        "--file", default=None, help="Restrict to one indexed file path (relative to repo root)"
    )
    p_ui_strings.add_argument(
        "--limit", type=int, default=25, help="Max results (default 25)"
    )
    p_ui_strings.add_argument("--json", action="store_true", help="Output results as JSON")

    p_docs = sub.add_parser(
        "docs",
        parents=[common],
        help="Index external documentation corpora ([docs], read-only)",
    )
    p_docs.add_argument(
        "paths",
        nargs="*",
        help=(
            "Corpus directories to index (default: [docs].paths from iacorrect.toml). "
            "Each corpus gets its own read-only index database outside the corpus."
        ),
    )
    p_docs.add_argument(
        "--full", action="store_true", help="Force a full rebuild of each corpus index"
    )
    p_docs.add_argument(
        "--force-reembed",
        action="store_true",
        help="Recompute every embedding (corpus embedding model change)",
    )

    p_search = sub.add_parser("search", parents=[common], help="Run hybrid search")
    p_search.add_argument("query", help='Search query (ex. : "refresh token null overwrite")')
    p_search.add_argument(
        "--mode",
        choices=("fts", "vector", "hybrid_rrf", "hybrid_graph", "hybrid_graph_ltr", "intent"),
        default=None,
        help=(
            "Search mode (default: hybrid_graph, toml : [search].mode). "
            "Recommended: hybrid_graph, hybrid_rrf, intent. Debug-only "
            "(single retrieval stage, for troubleshooting): fts = lexical only, "
            "vector = semantic only. hybrid_graph_ltr = hybrid_graph + re-classement "
            "LTR post-fusion (requiert un modèle : --ltr ou [search].ltr_model)."
        ),
    )
    p_search.add_argument(
        "--ltr",
        default=None,
        metavar="PATH",
        help="H4 : modèle LTR (JSON produit par `iacorrect ltr-train`) — re-classe "
        "post-fusion les candidats de hybrid_graph ; avec un modèle posé, le mode "
        "hybrid_graph bascule automatiquement en hybrid_graph_ltr "
        "(default: off, toml : [search].ltr_model)",
    )
    p_search.add_argument(
        "--top",
        type=_bounded_int(1, 200, "--top"),
        default=None,
        metavar="N",
        help="Number of results (default: 10, toml : [search].top)",
    )
    p_search.add_argument(
        "--include-tests", action="store_true", default=None,
        help="Inclure les fichiers de tests (rôle « test ») "
        "(default: false, toml : [search].include_tests)",
    )
    p_search.add_argument(
        "--include-docs", action="store_true", default=None,
        help="Inclure la documentation (rôle « doc » : .md, .txt, ...) "
        "(default: false, toml : [search].include_docs)",
    )
    p_search.add_argument(
        "--all-roles", action="store_true", default=None,
        help="Équivalent de --include-tests --include-docs (tests + docs) "
        "(default: false)",
    )
    p_search.add_argument(
        "--no-docs-corpus",
        action="store_true",
        default=False,
        help="Exclure les corpus externes déclarés ([docs].paths) de la "
        "recherche, même quand [docs].enabled = true "
        "(default: false)",
    )
    p_search.add_argument(
        "--scope",
        default=None,
        metavar="PATHS",
        help="Préfixes de dossiers (séparés par des virgules, ex. : src/main/java,src/test) "
        "pour restreindre les résultats ; repli sur la recherche globale si moins "
        "de 3 résultats correspondent au périmètre "
        "(default: global, toml : [search].scope)",
    )
    p_search.add_argument("--json", action="store_true", help="Output search hits as JSON")
    p_search.add_argument(
        "--min-sim",
        type=_bounded_float(0.0, 1.0, "--min-sim"),
        default=None,
        metavar="FLOAT",
        help="Drop hits without lexical evidence whose best vector similarity "
        "is below this value (0..1, default: off, toml : [search].min_sim)",
    )
    p_search.add_argument(
        "--min-score",
        type=_nonneg_float("--min-score"),
        default=None,
        metavar="FLOAT",
        help="Drop results whose final score is below this threshold "
        "(score scale depends on the mode; default: off, toml : [search].min_score)",
    )
    p_search.add_argument(
        "--max-score",
        type=_nonneg_float("--max-score"),
        default=None,
        metavar="FLOAT",
        help="Drop results whose final score is above this threshold "
        "(score scale depends on the mode; default: off, toml : [search].max_score)",
    )
    # P2-7 : groupe « Debug » — drapeaux de troubleshooting masqués du help
    # par défaut (révélés par --help-all), pleinement fonctionnels ailleurs.
    grp_debug = p_search.add_argument_group("Debug")
    grp_debug.add_argument(
        "--explain",
        action="store_true",
        help=_debug_help("Show matched symbol signature/details"),
    )
    p_search.add_argument(
        "--reindex",
        action="store_true",
        default=None,
        help="Force une ré-indexation ponctuelle avant la recherche "
        "(annule le défaut « pas de ré-indexation », toml : [search].no_reindex) "
        "(default: false)",
    )
    p_search.add_argument(
        "--no-reindex",
        action="store_true",
        default=None,
        help="Ne pas ré-indexer avant la recherche (comportement par défaut actuel ; "
        "conservé pour explicitude et compatibilité) "
        "(default: true, toml : [search].no_reindex)",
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
        default=None,
        metavar="N",
        help="Number of context files (default: 12, toml : [analyze].top)",
    )
    p_analyze.add_argument(
        "--max-tool-turns",
        type=_bounded_int(1, 20, "--max-tool-turns"),
        default=None,
        help="Max Pass 2 indexed tool-calling turns (default: 3, toml : [analyze].max_tool_turns)",
    )
    # Retour terrain 2026-12 : template de rapport Pass 2 personnalisable —
    # produit directement le rapport final (6 rubriques…) et évite un second
    # appel LLM côté orchestrateur. Défaut absent = sections intégrées.
    p_analyze.add_argument(
        "--report-template",
        default=None,
        metavar="PATH",
        help="Markdown file defining the final report structure (replaces the "
        "built-in sections; toml : [analyze].report_template)",
    )
    p_analyze.add_argument(
        "--no-code",
        action="store_true",
        default=None,
        help="Final report without code blocks (prose only; toml : [analyze].no_code)",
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
    # Lot D : export machine du benchmark (zéro rupture : le tableau texte
    # reste le défaut sans --json), dans le sillage de analyze --json (P1).
    p_bench.add_argument(
        "--json",
        action="store_true",
        help="Output the full benchmark results (cases_count, per-mode metrics, "
        "sample_cases) as JSON instead of the text table",
    )
    # Lot H0 : jeu curé de requêtes naturelles en complément des messages de
    # commit (proxy imparfait du langage utilisateur réel). Défaut : absent,
    # la sortie reste identique à l'exécution sans ce flag (zéro rupture).
    p_bench.add_argument(
        "--queries",
        default=None,
        metavar="FILE",
        help="Evaluate also a curated set of natural-language queries (JSON list "
        'of {"query": ..., "files": [...]}) under the "nl_queries" key',
    )
    # H4 : évalue en plus le mode hybrid_graph_ltr (hybrid_graph + re-classement
    # LTR) quand un modèle est fourni — mesure go/no-go avant activation.
    p_bench.add_argument(
        "--ltr",
        default=None,
        metavar="PATH",
        help="H4 : modèle LTR (JSON produit par `iacorrect ltr-train`) ; ajoute le "
        "mode hybrid_graph_ltr aux sections modes et nl_queries (default: off)",
    )

    p_ltr = sub.add_parser(
        "ltr-train",
        parents=[common],
        help="H4 : miner les labels Git et entraîner le modèle LTR (re-classement post-fusion)",
    )
    p_ltr.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="Chemin du modèle JSON à produire (ex. : .iacorrect/ltr.json)",
    )
    p_ltr.add_argument(
        "--pool",
        type=_bounded_int(5, 200, "--pool"),
        default=50,
        metavar="N",
        help="Taille du vivier de candidats par cas (default: 50)",
    )
    p_ltr.add_argument(
        "--epochs",
        type=_bounded_int(1, 5000, "--epochs"),
        default=400,
        metavar="N",
        help="Époques de descente de gradient (default: 400)",
    )
    p_ltr.add_argument(
        "--lr",
        type=_bounded_float(0.001, 10.0, "--lr"),
        default=0.5,
        metavar="FLOAT",
        help="Taux d'apprentissage (default: 0.5)",
    )
    p_ltr.add_argument(
        "--l2",
        type=_bounded_float(0.0, 1.0, "--l2"),
        default=0.01,
        metavar="FLOAT",
        help="Régularisation L2 (default: 0.01)",
    )
    p_ltr.add_argument(
        "--train-frac",
        type=_bounded_float(0.1, 0.95, "--train-frac"),
        default=0.8,
        metavar="FLOAT",
        help="Fraction des cas les plus anciens pour l'entraînement (split "
        "temporel ; le reste évalue le modèle) (default: 0.8)",
    )
    p_ltr.add_argument(
        "--json",
        action="store_true",
        help="Output the training report as JSON instead of the text summary",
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
    # Lot D : export machine de la comparaison indexed vs unindexed (zéro
    # rupture : le tableau texte reste le défaut sans --json).
    p_cmp.add_argument(
        "--json",
        action="store_true",
        help="Output the full comparison (per-ticket and totals metrics, "
        "diagnoses) as JSON instead of the text table",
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

