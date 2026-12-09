---
name: iacorrect
description: >-
  Autonomous codebase intelligence using IaCorrect (SQLite FTS5 + sqlite-vec + type graph).
  Use on any project to auto-bootstrap the index if missing, search symbols/concepts, and analyze tickets.
license: MIT
compatibility: opencode >= 1.0.0
---

# IaCorrect Skill

IaCorrect indexes a repository (Git, SVN, or plain directory) into a SQLite database
(FTS5 + sqlite-vec + type/co-change graph) and exposes 5 tools:
`iacorrect_stats`, `iacorrect_bootstrap`, `iacorrect_search`, `iacorrect_analyze`,
`iacorrect_index`.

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

## Troubleshooting

Common failures and their fixes (index not found, binary not found, wrong project root
in Code Mode/subagent contexts, unknown-parameter errors, low relevance): read
`references/troubleshooting.md`.