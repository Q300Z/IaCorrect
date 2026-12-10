# IaCorrect Antigravity CLI Plugin

Integrates [IaCorrect](https://github.com/Q300Z/IaCorrect) codebase intelligence into Antigravity CLI with workspace index detection, agent rules, progressive-disclosure skills, and an optional post-edit reindex hook.

## Contents

- `plugin.json` — Plugin manifest and suggested prompts.
- `hooks.json` — `iacorrect-session-context` (`SessionStart`, enabled) and `iacorrect-auto-reindex` (`PostToolUse`, disabled by default).
- `scripts/lib.sh` — Shared helpers (hook payload parsing + `iacorrect` binary resolution), sourced by both hooks.
- `scripts/session_status.sh` — Detects `iacorrect.toml`, `.iacorrect/index.db`, or `data/*.db`, injects a session hint, and triggers a background incremental sync.
- `scripts/post_edit_reindex.sh` — Runs incremental `iacorrect index` after file edits when enabled.
- `rules/AGENTS.md` — Instructs the agent to prefer `iacorrect search` / `iacorrect analyze` over broad recursive greps.
- `skills/` — `iacorrect-bootstrap`, `iacorrect-search`, `iacorrect-analyze`, `iacorrect-index`, and `iacorrect-query` (read-only SQL console for structural/enumeration questions) skills.

## Validation & Installation

From the IaCorrect repository root, the one-shot installer handles the CLI, Antigravity,
and OpenCode in one go (`--antigravity-only` / `--opencode-only` to narrow the scope):

```bash
./scripts/setup_integrations.sh --antigravity-only
```

Validate the plugin strictly:

```bash
agy plugin validate --strict ./integrations/antigravity/iacorrect
```

Install the plugin from the local directory:

```bash
agy plugin install ./integrations/antigravity/iacorrect
```

Verify installed plugins:

```bash
agy plugin list
```

## Auto-Reindex Hook

The `iacorrect-auto-reindex` (`PostToolUse`) hook in `hooks.json` is disabled by default (`"enabled": false`) so indexing only runs on commit/pull (via `scripts/install_git_hooks.sh`, or `scripts/install_git_hooks.ps1` on Windows) or session start. To enable per-edit reindexing, set `"enabled": true` under `iacorrect-auto-reindex` in `hooks.json`.

Both hooks run `iacorrect index` in the background and ignore its output (fire-and-forget by design): an indexing failure is never surfaced — verify freshness with `iacorrect stats` when in doubt. `iacorrect search` also reindexes automatically before searching (freshness gate).

## Windows

The hooks are bash scripts, so native Windows support requires **Git Bash in `PATH`**
(`hooks.json` hard-codes the `./scripts/*.sh` entry points; no PowerShell equivalent is
provided because the hook command itself is not platform-switchable).

Inside Git Bash, the scripts are Windows-aware:

- they detect the CLI at `.venv/Scripts/iacorrect.exe` as well as `.venv/bin/iacorrect`
  (and `~/.local/bin/iacorrect[.exe]`),
- they parse the hook payload with `python3`, falling back to `python` (then `jq`), so a
  `uv`-managed Python on Windows works out of the box.

If no interpreter is available, hooks degrade gracefully: they print `{}` and exit `0`
(no crash, no session context / no reindex — use the CLI manually instead).
