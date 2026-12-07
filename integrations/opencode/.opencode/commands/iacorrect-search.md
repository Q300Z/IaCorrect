---
description: Search the indexed codebase with iacorrect and inspect top matching files
agent: build
---

Use the `iacorrect_search` tool to search the codebase for:

`$ARGUMENTS`

Guidelines:
1. Call `iacorrect_search` with the query above (and `project` if a specific workspace project is named in the arguments).
2. Review the ranked results and inspect **only** the top returned files and their reported line ranges instead of scanning the entire repository.
3. Summarize the relevant symbols, call paths, and exact file paths/line ranges found.
