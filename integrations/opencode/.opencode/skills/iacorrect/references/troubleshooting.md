# IaCorrect troubleshooting

The CLI and the plugin fail **loudly and explicitly** — read the error message, it
always names the cause and the fix. The most common cases:

## Index not found

Message: `Index introuvable : <path>` followed by a list of existing `*.db` indexes
(found in `.iacorrect/` of the target, repo and cwd, sorted by most recent, with size
and indexed repo) and the fix options.

Fix: point `--db` at one of the listed indexes (or `iacorrect_bootstrap` /
`iacorrect_index` to create one). No silent fallback exists.

## Binary not found

Message: `IaCorrect : binaire introuvable (<bin>). Définissez IACORRECT_BIN ou
installez la CLI (pip/uv tool install iacorrect).`

Fix: set `IACORRECT_BIN` to the executable, or install `iacorrect` (pip/uv tool). The
runner also probes `<root>/.venv/bin/iacorrect` and `~/.local/bin/iacorrect` first.

## Wrong project root (Code Mode / subagent contexts)

In Code Mode or subagent sessions the tool context may not expose the worktree
directory, so root resolution can fall back to the server working directory (often the
home directory). Symptoms: `Répertoire du fichier index introuvable`, or a warning
`Index incohérent : construit pour « X », mais la cible courante est « Y »`.

Fix: set `IACORRECT_ROOT=<project root>` when starting OpenCode — when set it
**takes priority over** marker detection in both the plugin and the CLI (the runner
also pins it into every subprocess it spawns) — or run the `iacorrect` CLI directly
from the project root. The error is explicit — never treat results from a
mismatched index as valid. The warning also prints a copyable fix: `→ Pour utiliser
l'index existant, ajoutez : --repo <dépôt stocké>` (or reindex the current target
with `iacorrect index --repo <cible>`).

## No index detected (actionable message)

Message: `IaCorrect : aucun index détecté pour « <root> » (ni iacorrect.toml, ni
.iacorrect/*.db, ni data/*.db). Lancez iacorrect_bootstrap ...`

The plugin pre-checks `search`/`analyze`/`query`/`stats` and answers with this
message instead of letting the CLI fail raw — it means no index can exist for the
resolved root (wrong root, or never indexed).

Fix: run `iacorrect_bootstrap` (pass `deps` for linked subprojects), or pass
`repo`/`db` explicitly if the index lives elsewhere. Background: this guard comes
from the GoodFood incident, where auto-bootstrap once wrote artifacts at the wrong
location; indexes now always live next to the indexed repo
(`<repo_path>/.iacorrect/<repo-name>.db`, with a fallback to the legacy
`index.db` for repos indexed before the 2026-12-21 naming convention).

## Unknown project

Message: `Projet inconnu : '<name>'. Projets disponibles : ...`

Fix: check the `[projects.*]` names in `iacorrect.toml`, or drop `project`.

## Corrupted or locked index

Message: `Erreur SQLite : ... Index manquant, illisible ou verrouillé.`

Fix: rebuild with `iacorrect_index` (`full: true` for a full reindex). Full rebuilds
now empty and rebuild the tables **in place** (no file deletion), so they survive
Windows file locks: a concurrent process holding the DB makes SQLite honour
`busy_timeout` (10 s) instead of failing.

## File locked on Windows (WinError 32)

Message: `PermissionError [WinError 32]` / `IndexLockedError` naming the DB path,
with probable causes and actions (no traceback).

Cause: another process (a concurrent `iacorrect`, an IDE/Eclipse indexer, an
antivirus scan) holds the `.db` file open; Windows does not allow deleting a file
another handle has open.

Fix: close the competing process and retry, or exclude `.iacorrect/*.db` from the
antivirus. Retries (3× with backoff) already absorbed transient locks.

## Empty iacorrect.toml

Warning: `⚠ Fichier de configuration vide : <path>` — a TOML that parses to `{}`
(e.g. a 1-byte placeholder file) defines no projects; `--project` will fail and
`--all` lists nothing.

Fix: add `[projects.<name>]` entries (see `docs/CONFIGURATION.md` in the IaCorrect
repository, when checked out), or pass
`--repo`/`--db` directly without a config file.

## Garbled accents in console output (Windows)

Fixed since the robustness pack: the CLI forces UTF-8 on stdout/stderr at startup
(PEP 528), including when launched through a pipe by an agent, and the OpenCode
runner exports `PYTHONIOENCODING=utf-8`. If you still see `Ã©`-style mojibake, it
comes from the *terminal's* code page (e.g. `chcp 437`), not from IaCorrect.

## Low relevance

A warning appears when every hit is below the calibrated threshold (vector similarity
0.45 without lexical evidence) — the query is probably out of scope for this index.

Note the two metrics: the score displayed by default is an **RRF** fusion score
(top hits typically 0.02–0.05); the 0.45 threshold applies to **cosine similarity**
(`min_sim`). Do not compare the two. For exhaustive enumeration (« liste tout »),
`iacorrect_query` (structural SQL on the index) or grep are the right tools — search
is for orientation.

Fix: rephrase the query, or pass `min_sim` (e.g. `0.45`) to filter such hits explicitly.
Do not cite low-similarity hits as verified answers.

## LLM unreachable

Message: `Échec de communication avec le serveur LLM : ...` (affects `analyze` and
`summarize` only; search/index still work).

Fix: check the server is up, the URL in `iacorrect.toml` (or `--llm-url`), and that the
model is available.

## Unknown parameter

Message: `iacorrect_<tool> : paramètre(s) inconnu(s) : <keys>. Paramètres acceptés :
...`

This is intentional: tool schemas stay open so unknown keys are rejected loudly instead
of being silently stripped by OpenCode. Fix the parameter name using
`references/parameters.md`.

## IACORRECT_DB_PATH ignored

Warning: `IACORRECT_DB_PATH est ignoré en mode multi-projet (--all / --with-deps)`.

Fix: one env var cannot designate several indexes; use per-project `db_path` in
`iacorrect.toml`, or `--db` for a single project. Priority is `--db` > env > toml.

## Interrupted command

Message: `commande interrompue avant terme (délai/mémoire)` or an interruption notice.

Fix: rerun — indexing is incremental, so a retry resumes from where it stopped.