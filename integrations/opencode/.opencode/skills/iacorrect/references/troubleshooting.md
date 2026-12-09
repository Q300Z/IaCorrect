# IaCorrect troubleshooting

The CLI and the plugin fail **loudly and explicitly** — read the error message, it
always names the cause and the fix. The most common cases:

## Index not found

Message: `Index introuvable : <path>` followed by `Lancez l'indexation avant cette
commande`.

Fix: call `iacorrect_bootstrap` (first setup) or `iacorrect_index` (refresh), or run
`iacorrect index` from a terminal. No silent fallback exists.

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

Fix: set `IACORRECT_ROOT=<project root>` when starting OpenCode (honored by both the
plugin and the CLI), or run the `iacorrect` CLI directly from the project root. The
error is explicit — never treat results from a mismatched index as valid.

## Unknown project

Message: `Projet inconnu : '<name>'. Projets disponibles : ...`

Fix: check the `[projects.*]` names in `iacorrect.toml`, or drop `project`.

## Corrupted or locked index

Message: `Erreur SQLite : ... Index manquant, illisible ou verrouillé.`

Fix: rebuild with `iacorrect_index` (`full: true` for a full reindex).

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

## Low relevance

A warning appears when every hit is below the calibrated threshold (vector similarity
0.45 without lexical evidence) — the query is probably out of scope for this index.

Fix: rephrase the query, or pass `min_sim` (e.g. `0.45`) to filter such hits explicitly.
Do not cite low-similarity hits as verified answers.

## IACORRECT_DB_PATH ignored

Warning: `IACORRECT_DB_PATH est ignoré en mode multi-projet (--all / --with-deps)`.

Fix: one env var cannot designate several indexes; use per-project `db_path` in
`iacorrect.toml`, or `--db` for a single project. Priority is `--db` > env > toml.

## Interrupted command

Message: `commande interrompue avant terme (délai/mémoire)` or an interruption notice.

Fix: rerun — indexing is incremental, so a retry resumes from where it stopped.