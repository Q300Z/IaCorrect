---
name: iacorrect-index
description: Build or incrementally update the IaCorrect SQLite/FTS5/vector index and inspect index statistics.
---

# IaCorrect Index

Use this skill to initialize, incrementally update, or inspect the IaCorrect codebase index.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Check current index status:
   ```bash
   .venv/bin/iacorrect stats
   ```
3. Run an incremental index update:
   ```bash
   .venv/bin/iacorrect index
   ```
4. Useful options:
   - `--all` to index all workspace projects defined in `iacorrect.toml`.
   - `--full` to rebuild the index from scratch. Full rebuilds empty and rebuild the
     tables **in place** (no file deletion), so they survive Windows file locks
     (WinError 32); if a concurrent process still holds the DB, the error names the
     cause and the fix (close it, or exclude `.iacorrect/*.db` from the antivirus).
   - `--summarize` to generate LLM summaries for unsummarized classes.
   - `--generate-commit-messages` to LLM-draft subjects for commits whose VCS
     message is empty (from indexed file context only, never the diff; stored
     with `commits.source = 'llm'`; cap with `--max-commit-messages`).
