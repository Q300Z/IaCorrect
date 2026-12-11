---
name: iacorrect-query
description: Run read-only SQL queries against the IaCorrect SQLite index for structural and exhaustive questions (fields of a type, classes extending X, schema exploration) that ranked search cannot answer.
---

# IaCorrect Query

Use this skill for **structural/enumeration** questions (« liste tout », « tous les
champs de ce type », « qui étend X ») that ranked search is not designed for. Search
orients; query enumerates.

## Schema map (logical tables)

The index has ~9 logical tables. `sqlite_master` also lists FTS5 shadow tables
(`fts_*_content`, `fts_*_idx`, …) and vec0 internals (`vec_*_chunks`, …) — ignore those,
they are managed by the search engine.

| Table | Contains | Key columns |
| --- | --- | --- |
| `files` | one row per indexed file | `path`, `language`, `file_role`, `class_skeleton`, `summary` |
| `symbols` | extracted symbols (AST/regex) | `name`, `parent_name`, `symbol_type`, `start_line`, `end_line` |
| `type_relations` | type edges | `source_class`, `relation` (extends/implements/uses_type/calls), `target_type`, `target_fqn` (resolved FQN of Java `calls`, NULL otherwise), `source_method` (enclosing method of a `calls` edge, `''` otherwise), `line_start` (first call-site line, nullable) |
| `file_imports` | imports per file | `file_path`, `imported_symbol` |
| `co_changes` | co-change history (VCS) | `file_a`, `file_b`, `weight` |
| `commits` | commit history — change-intent messages (merges and mechanical release messages excluded) | `hash`, `message`, `committed_at`, `source` (`vcs` = human message, `llm` = LLM-drafted for empty-message commits) |
| `commit_files` | files touched per commit | `commit_hash`, `file_path` |
| `ui_strings` | UI / routing / i18n strings | `file_path`, `line`, `kind`, `key`, `text` |
| `meta` | index metadata | `key`, `value` |

Traps: `symbol_type` is extractor-dependent — probe with `SELECT DISTINCT symbol_type`
before filtering; class fields are NOT rows in `symbols` (they live in
`files.class_skeleton`, their types in `type_relations` `uses_type`); the enumerated
values of `relation` / `file_role` are subsets that vary by repo — sample with
`SELECT … GROUP BY <col>` before assuming a value exists. For exact columns of any
table use the live source of truth: `PRAGMA table_info(<table>)`.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Run a read-only SQL query against the index:
   ```bash
   .venv/bin/iacorrect query --sql "SELECT name, start_line, end_line FROM symbols WHERE parent_name = 'Otv'"
   ```
3. Useful patterns:
   - Explore the schema first: `query --sql "PRAGMA table_info(symbols)"` or
     `query --sql "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"`.
   - Types: `type_relations` (`extends`, `implements`, `uses_type`, `calls`), `symbols`
     (`symbol_type`, `parent_name`), `file_imports`, `files`, `co_changes`,
     `commits` / `commit_files` (change intent), `ui_strings`.
   - Machine-readable export: add `--json` (`{columns, rows, truncated}`);
     `--max-rows 0` disables the 100-row display cap.
4. Scope with `--project <name>`, `--repo <path>` or `--db <path>` as needed.

## Constraints

- Read-only: only `SELECT`, `WITH`, `PRAGMA`, `EXPLAIN` are accepted (connection opens
  in `mode=ro`); write statements are rejected with an explicit error.
- Discover the live schema first with `PRAGMA table_info(<table>)` or
  `SELECT sql FROM sqlite_master` — it always reflects the real index. `docs/SCHEMA.md`
  (in the IaCorrect repository, when checked out) is a deeper reference.
- If the query is about locating a pattern rather than enumerating, use
  `iacorrect search` instead.