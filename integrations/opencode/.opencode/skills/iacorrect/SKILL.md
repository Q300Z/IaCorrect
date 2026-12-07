---
name: iacorrect
description: Search, analyze, and maintain codebase indexes with iacorrect tools before reading files manually.
license: MIT
compatibility: opencode >= 1.0.0
---

# iacorrect Skill

Use the `iacorrect_*` tools to locate relevant code quickly and avoid blind repository-wide file scans.

## When to Use Each Tool

### `iacorrect_search`
Use for symbol lookup, keyword queries, or locating where a feature or behavior is implemented.
- Prefer the default `mode: "hybrid_graph"` for balanced FTS5, vector, and dependency-graph ranking.
- Use `mode: "fts"` for exact identifiers, class names, or error strings.
- Use `mode: "vector"` for conceptual or natural-language queries.
- Set `include_tests: true` only when investigating test suites or fixtures.
- After receiving results, read **only** the top returned files and line ranges to confirm details.

### `iacorrect_analyze`
Use when diagnosing bugs, investigating multi-file workflows, or planning changes for an issue description.
- Pass a clear, specific `issue` description.
- Always verify the cited files and methods by reading the actual source before proposing or applying edits.

### `iacorrect_index` & `iacorrect_stats`
Use when the index is missing, stale after large refactors/branch switches, or when checking coverage.
- Run `iacorrect_index` without `full: true` for fast incremental updates.
- Use `full: true` only when rebuilding from scratch.
- Use `summarize: true` (optionally tuning `max_summaries`) to generate LLM business summaries for unsummarized classes.
- Run `iacorrect_stats` to inspect indexed file, chunk, and symbol counts.

## Multi-Project Workspaces (`project` parameter)

When `iacorrect.toml` defines multiple projects:
- Pass `project: "<name>"` to `iacorrect_search`, `iacorrect_analyze`, `iacorrect_index`, or `iacorrect_stats` to scope execution to that project.
- In `iacorrect_index`, pass `all: true` to index all configured projects, or `with_deps: true` alongside `project` to include transitive `depends_on` projects.
