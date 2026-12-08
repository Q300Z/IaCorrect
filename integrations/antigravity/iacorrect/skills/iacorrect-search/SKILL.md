---
name: iacorrect-search
description: Search an indexed codebase using IaCorrect hybrid search (FTS5, vector embeddings, and dependency graph) before falling back to broad grep.
---

# IaCorrect Search

Use this skill to locate relevant files, classes, and symbols in a workspace indexed by IaCorrect.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Run hybrid search with a concise natural-language or symbol query:
   ```bash
   .venv/bin/iacorrect search "<query>" --top 10
   ```
3. Useful options:
   - `--mode {fts,vector,hybrid_rrf,hybrid_graph}` to select a specific retrieval mode.
   - `--project <name> --with-deps` (always include `--with-deps` when `iacorrect.toml` links related projects via `depends_on`, even across different disks) or `--all`.
   - `--include-tests` when test files are relevant.
4. Read only the top-ranked files returned by `iacorrect search` instead of scanning the repository broadly.
