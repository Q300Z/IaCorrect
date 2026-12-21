---
name: iacorrect
description: >-
  Autonomous codebase intelligence using IaCorrect (SQLite FTS5 + sqlite-vec + type graph).
  Use on any project to auto-bootstrap the index if missing, search symbols/concepts, and analyze tickets.
license: MIT
compatibility: opencode >= 2.0.0
---

# IaCorrect Skill

IaCorrect indexes a repository (Git, SVN, or plain directory) into a SQLite database
(FTS5 + sqlite-vec + type/co-change graph) and exposes 10 tools:
`iacorrect_stats`, `iacorrect_bootstrap`, `iacorrect_search`, `iacorrect_analyze`,
`iacorrect_index`, `iacorrect_query`, plus the granular 100 % SQL tools
`iacorrect_find_references`, `iacorrect_find_implementations`, `iacorrect_skeleton`
and `iacorrect_ui_strings` (no embedder, no LLM — instant).

## Workflow

1. **Auto-Bootstrap (zero manual setup)**:
   - On your first codebase exploration, call `iacorrect_stats`.
   - If no index exists yet, call `iacorrect_bootstrap` immediately (pass `deps` if the
     workspace has linked subprojects/libraries, even across different disks) — never ask
     the user to configure IaCorrect manually.
2. **Search & Analyze**:
   - Prefer `iacorrect_search` (default mode `hybrid_graph`) or `iacorrect_analyze`
     before broad recursive `grep` or directory scans.
   - Use `project` when working in a multi-project `iacorrect.toml` workspace.
3. **Incremental Maintenance**:
   - After editing code or pulling commits, run `iacorrect_index` (or `/iacorrect-index`)
     to refresh the SQLite index incrementally.
   - `iacorrect_search` also refreshes the index automatically before searching
     (freshness gate); hits whose file changed since the last index pass are tagged
     `stale` — re-read those files before citing them.

## Locating vs enumerating

- **Locate a pattern** (« où est ce pattern ? »): `iacorrect_search` / `iacorrect_analyze`
  return ranked candidates. Default scores are RRF fusion scores (~0.02–0.05 for top
  hits); the calibrated 0.45 threshold applies to cosine similarity (`min_sim`), not to
  RRF — never compare the two. `iacorrect_analyze` also reports a `confidence` field
  (high/medium/low) derived from candidate scores: **`low` means the ticket is probably
  out of scope** — say so instead of inventing a diagnosis.
- **Target a known symbol** (« où est utilisé/défini `X` ? »): the granular tools beat grep
  and full-file reads — `iacorrect_find_references` (exact symbol references),
  `iacorrect_find_implementations` (classes extending/implementing a type),
  `iacorrect_skeleton` (file structure before reading it), `iacorrect_ui_strings` (trace a
  user-visible label back to its source). All are instant SQL lookups on the index.
- **Enumerate exhaustively** (« liste tout »): use `iacorrect_query` for structural
  questions answered by the index itself — fields of a type, classes extending/implementing
  X, files importing a symbol, schema exploration. Read `references/schema-map.md` first
  for the logical-table map (which table, key columns, traps); then `PRAGMA table_info(...)`
  for exact columns. It is read-only SQL (SELECT/WITH/PRAGMA/EXPLAIN). For raw exhaustive
  listing, follow up with grep on the files the index points to.

## Search discipline (anti-hallucination)

Search returns **ranked candidates, not verified answers**.

- Inspect only the top returned files and their reported line ranges instead of scanning
  the whole repository.
- Always confirm the exact lines you cite (read/sed) before stating them as fact.
- If results look weak (low similarity, low-relevance warning), rephrase the query or
  raise `min_sim` (see `references/parameters.md`) before citing files.

## Ticket / bug analysis recipe

1. Call `iacorrect_analyze` with the ticket text (pass `project` if a workspace project
   is named; it runs 2-pass retrieval plus bounded LLM tool turns).
2. Read the cited files and methods directly to verify the analysis against the current
   source code.
3. Present a verified root-cause summary, impacted files/methods, and concrete next steps.

## Parameters

Full reference for every tool parameter (modes, limits, `min_sim` semantics and the
calibrated 0.45 threshold, `with_deps` constraints, scoping rules, environment
variables): read `references/parameters.md`.

Key traps:

- `with_deps` is **ignored unless `project` is set** (search and analyze).
- `min_sim` drops hits without lexical (FTS) evidence whose vector similarity is below
  the threshold; 0.45 is the calibrated warning threshold.
- In Code Mode / subagent contexts (no worktree info) root detection can fall back to
  the home directory: pass `repo`/`db` explicitly to any tool (runtime escape hatch),
  or set `IACORRECT_ROOT` when starting the server — when set, `IACORRECT_ROOT`
  **takes priority over** worktree/marker detection (deterministic escape hatch).
- `iacorrect_bootstrap` (with `deps`) **refuses to overwrite** an existing
  `iacorrect.toml`; edit it manually or rename it first.
- `iacorrect_bootstrap` keeps every artifact next to the indexed repo: the index
  goes to `<repo_path>/.iacorrect/<repo-name>.db` (2026-12-21 naming convention),
  and the `deps` toml to
  `<repo_path>/iacorrect.toml` (all paths inside it absolute) — never polluting a
  workspace root when `repo_path` points elsewhere (GoodFood incident, fixed).
- When no index can exist for the resolved root, `search`/`analyze`/`query`/`stats`
  return an actionable « lancez iacorrect_bootstrap » message instead of a raw
  CLI error — follow it rather than retrying the same call.

## Troubleshooting

Common failures and their fixes (index not found, binary not found, wrong project root
in Code Mode/subagent contexts, unknown-parameter errors, low relevance): read
`references/troubleshooting.md`.