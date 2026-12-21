---
name: iacorrect-search
description: Search an indexed codebase using IaCorrect hybrid search (FTS5, vector embeddings, and dependency graph) before falling back to broad grep.
---

# IaCorrect Search

Use this skill to locate relevant files, classes, and symbols in a workspace indexed by IaCorrect.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Run search with a concise natural-language or symbol query (retrieval
   mode and result counts come from `iacorrect.toml` — `[search].mode` /
   `[search].top`):
   ```bash
   .venv/bin/iacorrect search "<query>"
   ```
3. Useful options:
   - `--mode {fts,vector,hybrid_rrf,hybrid_graph,intent}` to select a specific retrieval mode (`intent` = files touched by commits with a similar message).
   - `--project <name> --with-deps` (always include `--with-deps` when `iacorrect.toml` links related projects via `depends_on`, even across different disks) or `--all`.
   - `--include-tests` when test files are relevant.
   - `--scope <prefixes>` (comma-separated folder prefixes, e.g. `src/main/java,src/test`) to hard-restrict results to a perimeter; falls back to the global index when fewer than 3 results match.
4. Read only the top-ranked files returned by `iacorrect search` instead of scanning the repository broadly.
5. Notes:
   - Search refreshes the index automatically before searching (freshness gate); hits
     whose file changed since the last index pass are tagged `stale` — re-read them
     before citing.
   - The default score is an RRF fusion score (top hits typically 0.02–0.05); the
     calibrated 0.45 threshold applies to cosine similarity (`--min-sim`), not to RRF.
   - Search orients (« où est ce pattern ? »); for exhaustive enumeration use
     `iacorrect query` (read-only SQL, skill `iacorrect-query`) or grep.
