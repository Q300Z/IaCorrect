---
name: iacorrect
description: >-
  Autonomous codebase intelligence using IaCorrect (SQLite FTS5 + sqlite-vec + type graph).
  Use on any project to auto-bootstrap the index if missing, search symbols/concepts, and analyze tickets.
license: MIT
compatibility: opencode >= 1.0.0
---

# IaCorrect Skill

1. **Auto-Bootstrap (zero manual setup)**:
   - On your first codebase exploration, call `iacorrect_stats`.
   - If no index exists yet, call `iacorrect_bootstrap` immediately (pass `deps` if the workspace has linked subprojects/libraries, even across different disks) — never ask the user to configure IaCorrect manually.
2. **Search & Analyze**:
   - Prefer `iacorrect_search` (hybrid_graph) or `iacorrect_analyze` before broad recursive `grep`.
   - Use `project` when working in a multi-project `iacorrect.toml` workspace.
3. **Incremental Maintenance**:
   - After editing code or pulling commits, run `iacorrect_index` (or `/iacorrect-index`) to refresh the SQLite index incrementally.
