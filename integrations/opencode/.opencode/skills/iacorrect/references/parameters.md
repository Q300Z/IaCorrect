# IaCorrect tool parameters

All tool schemas stay **open** on purpose: unknown keys are rejected with an explicit
error listing the accepted parameters (OpenCode 2.4.x would otherwise strip them
silently). Never guess a parameter name — the error message lists what is accepted.

## iacorrect_stats

| Param | Type | Notes |
| --- | --- | --- |
| `project` | string | Optional project name from `iacorrect.toml`. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

## iacorrect_bootstrap

| Param | Type | Notes |
| --- | --- | --- |
| `repo_path` | string | Repository path, default `.`. |
| `project_name` | string | Optional project name (defaults to the repo folder name when `deps` is used). |
| `deps` | array of `{name, path}` | Optional linked dependency projects (e.g. `common-lib`, `backend`), even on other disks. |

Behaviour:

- With `deps`: writes `iacorrect.toml` **next to the main project**
  (`<repo_path>/iacorrect.toml`, not the workspace root) with one `[projects.<name>]`
  entry per dependency plus `depends_on`, all paths absolute so they resolve the same
  wherever the CLI runs from, then runs `index --all --full`. **Refuses to overwrite**
  an existing `iacorrect.toml` (explicit error) — edit it manually or rename it first.
- Without `deps`: ensures `<repo_path>/.iacorrect/` exists (and adds `.iacorrect/` to
  `.gitignore` line-by-line when a Git repo), then indexes the target repo into
  `<repo_path>/.iacorrect/<repo-name>.db` (2026-12-21 naming convention; legacy
  `index.db` still resolved as fallback) — never at the workspace root when `repo_path`
  points elsewhere.

`repo`/`db` overrides: not applicable to `bootstrap` (it uses `repo_path` and creates
the index itself); every other tool accepts `repo`/`db` as a runtime escape hatch.

## iacorrect_search

| Param | Type | Notes |
| --- | --- | --- |
| `query` | string (required) | Natural language or symbol query. |
| `project` | string | Project name from `iacorrect.toml`. |
| `mode` | enum | `fts`, `vector`, `hybrid_rrf`, `hybrid_graph`, `intent` (omitted: `iacorrect.toml` `[search].mode`, default `hybrid_graph`). `fts` is the cheapest (no embedding model loaded). `intent` ranks files by the messages of similar past commits (change-intent space). |
| `top` | integer 1–50 | Omitted: `iacorrect.toml` `[search].top` (default 10). |
| `with_deps` | boolean | **Ignored unless `project` is set.** |
| `include_tests` | boolean | Include test files. |
| `min_sim` | number 0–1 | Drop hits without lexical (FTS) evidence whose vector similarity is below the threshold. Calibrated warning threshold: **0.45** (below it, hits are usually out-of-scope noise). Note: this threshold applies to cosine similarity, **not** to the displayed RRF score (top hits are typically 0.02–0.05). |
| `scope` | string[] | Folder prefixes to hard-restrict results to (e.g. `["src/main/java", "src/test"]`); falls back to the global index automatically when fewer than 3 results match the scope. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

## iacorrect_analyze

| Param | Type | Notes |
| --- | --- | --- |
| `issue` | string (required) | Bug ticket or architecture question. |
| `project` | string | Project name from `iacorrect.toml`. |
| `top` | integer 1–30 | Omitted: `iacorrect.toml` `[analyze].top` (default 12). |
| `with_deps` | boolean | **Ignored unless `project` is set.** |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Runs 2-pass retrieval plus bounded LLM tool turns end-to-end.

## iacorrect_index

| Param | Type | Notes |
| --- | --- | --- |
| `project` | string | Project name from `iacorrect.toml`. |
| `all` | boolean | Index every project of the workspace. |
| `with_deps` | boolean | Also index the project's dependencies. |
| `full` | boolean | Force a full (non-incremental) reindex. |
| `summarize` | boolean | Also generate LLM summaries (auto-confirmed with `-y`). |
| `max_summaries` | integer 1–500 | Omitted: `iacorrect.toml` `[index].max_summaries` (default 60) when `summarize` is set. |
| `generate_commit_messages` | boolean | LLM-draft subjects for commits whose VCS message is empty, from indexed file context only (never the diff); stored with `commits.source = 'llm'`. |
| `max_commit_messages` | integer 0–100000 | Cap on drafted empty-message commits (0 = all); omitted: `iacorrect.toml` `[index].max_commit_messages` (default 100) when `generate_commit_messages` is set. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Incremental by default: only changed files are re-indexed. `full: true` now empties and
rebuilds the tables **in place** (no file deletion), so it survives Windows file locks
(WinError 32) — a concurrent process holding the DB makes SQLite honour `busy_timeout`
instead of failing an unlink.

## iacorrect_query

| Param | Type | Notes |
| --- | --- | --- |
| `sql` | string (required) | Read-only SQL statement. Only `SELECT`, `WITH`, `PRAGMA`, `EXPLAIN` are accepted (the connection runs in `mode=ro` — writes are impossible). |
| `project` | string | Project name from `iacorrect.toml`. |
| `json` | boolean | Return `{columns, rows, truncated}` as JSON instead of a text table. |
| `max_rows` | integer ≥0 | Max rows displayed (0 = unlimited, default 100). |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Use for **structural/enumeration** questions the index can answer directly: fields of a
type, classes extending/implementing X, files importing a symbol, schema exploration
(`PRAGMA table_info(<table>)`). For locating patterns prefer `iacorrect_search`.
Discover the live schema first (`PRAGMA table_info(<table>)` or `SELECT sql FROM
sqlite_master WHERE sql IS NOT NULL`) — it always reflects the real index. A deeper
reference is `docs/SCHEMA.md` in the IaCorrect repository, when that repo is checked out.

## iacorrect_find_references

| Param | Type | Notes |
| --- | --- | --- |
| `symbol` | string (required) | Symbol to locate — simple name (`login`) or qualified (`UserService.login`). Exact FTS5 match on indexed code/config symbols. |
| `limit` | integer 1–100 | Max results (default 15). |
| `project` | string | Project name from `iacorrect.toml`. |
| `json` | boolean | Return a JSON array of `{file_path, parent_name, name, start_line, end_line}`. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Answers « où est utilisé/défini X ? » without grep: text output is `- <file>:<start>-<end>  <Parent.symbol>`.
Granular 100 % SQL tool — no embedder, no LLM: instant. For semantic/variant queries prefer
`iacorrect_search`.

## iacorrect_find_implementations

| Param | Type | Notes |
| --- | --- | --- |
| `type_name` | string (required) | Type (class/interface) to search implementors for, e.g. `PaymentGateway`. |
| `limit` | integer 1–100 | Max results (default 12). |
| `project` | string | Project name from `iacorrect.toml`. |
| `json` | boolean | Return a JSON array of `{file_path, source_class, relation, target_type}`. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Lists classes/interfaces that `extend`/`implement` the type from indexed type relations
(`implements`, `extends`). Granular 100 % SQL tool — no embedder, no LLM.

## iacorrect_skeleton

| Param | Type | Notes |
| --- | --- | --- |
| `file` | string (required) | File path relative to the indexed repository root (the `files.path` column). |
| `project` | string | Project name from `iacorrect.toml`. |
| `json` | boolean | Return `{file, skeleton}` as JSON (`skeleton` null when no skeleton is indexed). |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Prints the indexed class skeleton (fields, methods, signatures) — the cheap way to
understand a file's structure before reading it fully. Errors when the path matches no
indexed file or the file has no skeleton. Granular 100 % SQL tool — no embedder, no LLM.

## iacorrect_ui_strings

| Param | Type | Notes |
| --- | --- | --- |
| `query` | string (required) | Keyword looked for in UI string text or key (substring match). |
| `file` | string | Restrict the search to one indexed file path (relative to repo root). |
| `limit` | integer 1–200 | Max results (default 25). |
| `project` | string | Project name from `iacorrect.toml`. |
| `json` | boolean | Return a JSON array of `{file_path, line, kind, key, text}`. |
| `repo` | string | Repository path override (`--repo`); relative paths resolve against the project root. |
| `db` | string | SQLite index path override (`--db`); relative paths resolve against the project root. |

Traces a user-visible text (label, message, i18n key) back to its source. Granular
100 % SQL tool — no embedder, no LLM.

## Scoping & binary resolution (runner)

Scope resolution order:

1. `iacorrect.toml` (or `IACORRECT_CONFIG` override) exists → `--config <toml>`, plus
   `--project` when given.
2. Otherwise `<root>/.iacorrect/<repo-name>.db` exists (legacy `index.db` as
   fallback) → `--repo <root> --db <db>`.
3. Otherwise fall back to `--project`/`--repo` defaults (the CLI fails explicitly with
   "Index introuvable" when nothing matches).

Binary resolution order: `IACORRECT_BIN` → `<root>/.venv/bin/iacorrect` (Windows:
`<root>\.venv\Scripts\iacorrect.exe`) → `~/.local/bin/iacorrect` → `iacorrect` on PATH.

## Environment variables

| Variable | Effect |
| --- | --- |
| `IACORRECT_BIN` | Explicit path to the `iacorrect` executable. |
| `IACORRECT_CONFIG` | Path to `iacorrect.toml` passed via `--config`. |
| `IACORRECT_ROOT` | Fallback project root when context provides no worktree/directory (Code Mode, subagents). |
| `IACORRECT_DB_PATH` | CLI-level DB override; priority `--db` > env > toml (ignored with a warning in multi-project workspaces). |
| `IACORRECT_EMBEDDING_URL` | Optional OpenAI-compatible embeddings server (GPU, llama.cpp Vulkan). When set, vectorization goes through HTTP (`RemoteEmbedder`) instead of local CPU `fastembed`; the index records the identity `remote:<url>` and a backend switch forces a full rebuild. Equivalent to `[embeddings].base_url` in toml / `--embedding-url` on the CLI (highest priority). The legacy unprefixed name `EMBEDDING_URL` still works but is deprecated. |