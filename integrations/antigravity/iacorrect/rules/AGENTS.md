# IaCorrect Codebase Intelligence

When an IaCorrect index is present in the workspace (`iacorrect.toml` or `data/*.db`):

- Prefer `iacorrect search` (or `.venv/bin/iacorrect search`) over broad recursive `grep` / `rg` to locate relevant files, classes, and symbols using hybrid FTS5 + vector + graph ranking.
- Use `iacorrect analyze "<issue>"` (or `.venv/bin/iacorrect analyze`) for end-to-end issue triage and context gathering before making broad edits.
- Use `iacorrect stats` to inspect indexed projects and coverage, and `iacorrect index` for incremental updates after significant codebase changes.
