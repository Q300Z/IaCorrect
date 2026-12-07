---
description: Update the iacorrect index and report index statistics
agent: build
---

Update the `iacorrect` codebase index for:

`$ARGUMENTS`

Guidelines:
1. Run `iacorrect_index` (pass `project`, `all`, `with_deps`, `full`, or `summarize` as appropriate based on `$ARGUMENTS`; if no arguments are given, run an incremental index).
2. Run `iacorrect_stats` afterward (matching the same `project` scope if specified).
3. Report the indexing outcome and current index statistics (files, chunks, symbols, and summary counts).
