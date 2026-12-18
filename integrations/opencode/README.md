# OpenCode Integration for `iacorrect`

Portable OpenCode plugin, slash commands, and skill for [`iacorrect`](https://github.com/iacorrect/iacorrect) codebase search, issue analysis, and indexing.

## Contents

- `.opencode/plugins/iacorrect.ts` — OpenCode v2 plugin (`@opencode/plugin`) : enregistre les 6 outils `iacorrect_bootstrap`, `iacorrect_search`, `iacorrect_analyze`, `iacorrect_index`, `iacorrect_stats` et `iacorrect_query`, et injecte automatiquement les règles IaCorrect « Auto-Bootstrap & Search First » dans les agents OpenCode.
- `.opencode/lib/iacorrect-runner.ts` — Shared CLI binary and workspace scope resolver (Windows : `.venv/Scripts/iacorrect.exe`).
- `.opencode/commands/iacorrect-search.md` — `/iacorrect-search` command.
- `.opencode/commands/iacorrect-analyze.md` — `/iacorrect-analyze` command.
- `.opencode/commands/iacorrect-index.md` — `/iacorrect-index` command.
- `.opencode/commands/iacorrect-query.md` — `/iacorrect-query` command (read-only SQL).
- `.opencode/skills/iacorrect/SKILL.md` — Agent skill explaining tool selection and multi-project usage.
- `.opencode/skills/iacorrect/references/` — On-demand references : `parameters.md` (tool parameters + env vars), `schema-map.md` (index schema), `troubleshooting.md` (common errors).
- `package.json` — Minimal `@opencode/plugin` dependency manifest.

## Prerequisites

1. `iacorrect` installed in your project virtualenv (`.venv/bin/iacorrect`), `~/.local/bin/iacorrect`, on `PATH`, or pointed to via `IACORRECT_BIN`.
2. An indexed repository (or run `/iacorrect-index` after installing).

## Installation

### One-shot (from the IaCorrect repository)

`scripts/setup_integrations.sh` installs the CLI (`uv tool install --editable`), the
Antigravity plugin, and this OpenCode plugin in one go — strict validation for
Antigravity, dependency install for OpenCode:

```bash
./scripts/setup_integrations.sh                                        # CLI + both integrations (OpenCode global)
./scripts/setup_integrations.sh --opencode-only --target /path/to/repo  # project-local OpenCode
./scripts/setup_integrations.sh --check                                # verify sync drift, change nothing
```

### Option A: Project-local (recommended)

Copy or symlink the `.opencode/` directory and install dependencies in your target repository root:

```bash
# Copy into your project
cp -r path/to/iacorrect/integrations/opencode/.opencode /path/to/your/repo/
cp path/to/iacorrect/integrations/opencode/package.json /path/to/your/repo/.opencode/

# Install plugin dependency (using bun or npm)
cd /path/to/your/repo/.opencode && bun install
```

Or symlink `.opencode` directly if you want updates to stay linked:

```bash
ln -s /path/to/iacorrect/integrations/opencode/.opencode /path/to/your/repo/.opencode
cd /path/to/iacorrect/integrations/opencode && bun install
```

### Option B: Global (`~/.config/opencode/`)

```bash
mkdir -p ~/.config/opencode
cp -r path/to/iacorrect/integrations/opencode/.opencode/* ~/.config/opencode/
cp path/to/iacorrect/integrations/opencode/package.json ~/.config/opencode/
cd ~/.config/opencode && bun install
```

## Environment Variables

| Variable | Description | Default |
| --- | --- | --- |
| `IACORRECT_BIN` | Explicit path to the `iacorrect` executable | `<root>/.venv/bin/iacorrect` (Windows : `<root>\.venv\Scripts\iacorrect.exe`), `~/.local/bin/iacorrect`, or `iacorrect` |
| `IACORRECT_CONFIG` | Path to `iacorrect.toml` passed via `--config` | Auto-discovered by `iacorrect` in working directory |
| `IACORRECT_ROOT` | Fallback project root when the context provides no worktree/directory (Code Mode, subagents) | none (worktree detection) |
| `IACORRECT_DB_PATH` | CLI-level database override, inherited by every subprocess (priority `--db` > env > toml) | none (auto-discovery) |
| `IACORRECT_TIMEOUT_MS` | Per-invocation CLI timeout, in milliseconds | `600000` (10 min) |
| `EMBEDDING_URL` | Optional OpenAI-compatible embeddings server (GPU) used for vectorization instead of local CPU `fastembed` (priority `--embedding-url` > toml `[embeddings].base_url` > env) | none (CPU `fastembed`) |

## Examples

### Slash Commands

- `/iacorrect-search authentication token refresh`
- `/iacorrect-analyze NPE in OrderService.checkout when cart is empty`
- `/iacorrect-index --project backend`
- `/iacorrect-query tous les champs de la classe OrderService`

### Tool Calls

```text
iacorrect_bootstrap(project_name="frontend", deps=[{name: "backend", path: "/mnt/diskA/backend"}])
iacorrect_search(query="OrderService.checkout", mode="hybrid_graph", top=10)
iacorrect_analyze(issue="Duplicate invoice generated on retry", project="billing", top=12)
iacorrect_index(project="billing", with_deps=true)
iacorrect_stats(project="billing")
iacorrect_query(sql="SELECT relation, target_type FROM type_relations WHERE target_type = 'OrderService'", project="billing", json=true)
```
