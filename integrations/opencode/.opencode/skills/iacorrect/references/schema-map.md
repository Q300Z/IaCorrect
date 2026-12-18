# IaCorrect index — schema map (logical tables)

Compact map of the tables you can query with `iacorrect query`. The index also
contains FTS5 shadow tables (`fts_*_content`, `fts_*_idx`, `fts_*_config`, …) and
vec0 internals (`vec_*_chunks`, `vec_*_rowids`, `vec_*_info`, …) — **ignore those**:
they are managed by the search engine, not meant for direct SQL.

| Table | Contains | Key columns | Typical questions |
| --- | --- | --- | --- |
| `files` | one row per indexed file | `path`, `language`, `file_role`, `class_skeleton`, `summary` | what files exist; skeleton / summary of a file |
| `symbols` | extracted symbols (AST or regex per language) | `name`, `parent_name`, `symbol_type`, `start_line`, `end_line`, `file_path` | functions / methods / classes; a symbol by name or parent; line ranges |
| `type_relations` | type edges | `source_class`, `relation`, `target_type`, `target_fqn` (nullable; resolved FQN of Java `calls`), `source_method` (enclosing method of a `calls` edge, `''` otherwise), `line_start` (first call-site line, nullable), `file_path` | who extends / implements / calls X; what types does Y use; what does method M call |
| `file_imports` | imports per file | `file_path`, `imported_symbol` | what does file X import; who imports Y |
| `co_changes` | co-change history from VCS | `file_a`, `file_b`, `weight` | which files change together |
| `commits` | commit history (change-intent messages; merges and mechanical release messages excluded) | `hash`, `message`, `committed_at`, `source` (`vcs` = human message, `llm` = LLM-drafted for empty-message commits) | what did past commits say; find commits similar to a need |
| `commit_files` | files touched per commit | `commit_hash`, `file_path` | which files did commit X touch; which commits touched file Y |
| `ui_strings` | UI / routing / i18n strings | `file_path`, `line`, `kind`, `key`, `text` | routing or translation strings |
| `meta` | key/value index metadata | `key`, `value` | `repo_root`, `repo_identity`, `embedding_model` (model name, or `remote:<url>` when an embeddings server is configured), `embedding_dim`, `last_indexed_commit`, `last_dirty_paths` |

Enumerated values (the subset present depends on the language / extractors):

- `type_relations.relation` ∈ `extends` / `implements` / `uses_type` / `calls`;
  Java `calls` additionally carry the resolved FQN of the target in `target_fqn`
  (NULL for the other relations and for legacy rows), plus the enclosing method
  in `source_method` and the first call-site line in `line_start` (`''` / NULL
  for class-level relations and legacy rows).
- `files.file_role` ∈ `code` / `test` / `doc` / `config`.

Full-text and vector tables are internal: `fts_symbols`, `fts_files`, `fts_ui`
(keyword search) and `vec_symbols` / `vec_summaries` / `vec_commits` /
`vec_item_map` (embeddings). For those, prefer `iacorrect_search` — do not
hand-query them.

## Traps (avoid wasted queries)

- **`symbol_type` is extractor-dependent.** Probe before filtering:
  `SELECT DISTINCT symbol_type FROM symbols`. A Python/JS base only contains the
  subset its own files produce — not all 57 documented values.
- **Java/Python class fields are NOT rows in `symbols`.** No extractor emits
  `symbol_type = 'field'`; fields live in `files.class_skeleton` and their types
  appear in `type_relations` (`uses_type`). Two exceptions: C++ emits
  `cpp_field` rows, and Prisma emits `prisma_field` rows (model fields).
- **`relation` / `file_role` subsets vary by repo.** A Python repo may show only
  `extends`; sample with `SELECT … GROUP BY <col>` before assuming a value exists.

## Drill down when unsure

This map tells you *which* table to target. For the exact columns of any table, use
the live source of truth — `PRAGMA table_info(<table>)` or
`SELECT sql FROM sqlite_master WHERE name = '<table>'`. A deeper reference is
`docs/SCHEMA.md` in the IaCorrect repository, when that repo is checked out.