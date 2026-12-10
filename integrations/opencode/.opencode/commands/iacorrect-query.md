---
description: Run read-only SQL against the IaCorrect index for structural/enumeration questions
agent: build
---

Use the `iacorrect_query` tool to answer this structural question with read-only SQL against the index:

`$ARGUMENTS`

Guidelines:
1. Call `iacorrect_query` with a `SELECT`/`WITH`/`PRAGMA`/`EXPLAIN` statement (and `project` if a specific workspace project is named in the arguments). Use `json: true` for machine-readable output and `max_rows: 0` for an unlimited display.
2. Pick the right table from the iacorrect skill's schema map (`references/schema-map.md` — logical tables, key columns, traps). Then explore the live schema when unsure — it reflects the real index: `PRAGMA table_info(<table>)` or `SELECT sql FROM sqlite_master WHERE sql IS NOT NULL`. A deeper reference is `docs/SCHEMA.md` in the IaCorrect repository, when that repo is checked out.
3. Summarize the results, citing exact file paths and line ranges when available. Remember: query enumerates (structural questions), search orients (pattern location) — if the question is really « where is this pattern », use `iacorrect_search` instead.