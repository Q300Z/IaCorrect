---
name: iacorrect-query
description: Run read-only SQL queries against the IaCorrect SQLite index for structural and exhaustive questions (fields of a type, classes extending X, schema exploration) that ranked search cannot answer.
---

# IaCorrect Query

Use this skill for **structural/enumeration** questions (« liste tout », « tous les
champs de ce type », « qui étend X ») that ranked search is not designed for. Search
orients; query enumerates.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Run a read-only SQL query against the index:
   ```bash
   .venv/bin/iacorrect query --sql "SELECT name, start_line, end_line FROM symbols WHERE parent_name = 'Otv'"
   ```
3. Useful patterns:
   - Explore the schema first: `query --sql "PRAGMA table_info(symbols)"` or
     `query --sql "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL"`.
   - Types: `type_relations` (`extends`, `implements`, `uses_type`), `symbols`
     (`symbol_type`, `parent_name`), `file_imports`, `files`, `co_changes`, `ui_strings`.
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