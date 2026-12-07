# OpenCode Integration for `iacorrect`

Portable OpenCode plugin, slash commands, and skill for [`iacorrect`](https://github.com/iacorrect/iacorrect) codebase search, issue analysis, and indexing.

## Contents

- `.opencode/plugins/iacorrect.ts` — Registers `iacorrect_search`, `iacorrect_analyze`, `iacorrect_index`, and `iacorrect_stats` tools, plus optional debounced auto-reindexing on `file.edited`.
- `.opencode/commands/iacorrect-search.md` — `/iacorrect-search` command.
- `.opencode/commands/iacorrect-analyze.md` — `/iacorrect-analyze` command.
- `.opencode/commands/iacorrect-index.md` — `/iacorrect-index` command.
- `.opencode/skills/iacorrect/SKILL.md` — Agent skill explaining tool selection and multi-project usage.
- `package.json` — Minimal `@opencode-ai/plugin` dependency manifest.

## Prerequisites

1. `iacorrect` installed in your project virtualenv (`.venv/bin/iacorrect`), on `PATH`, or pointed to via `IACORRECT_BIN`.
2. An indexed repository (or run `/iacorrect-index` after installing).

## Installation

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
| `IACORRECT_BIN` | Explicit path to the `iacorrect` executable | `<root>/.venv/bin/iacorrect` if present, else `iacorrect` |
| `IACORRECT_CONFIG` | Path to `iacorrect.toml` passed via `--config` | Auto-discovered by `iacorrect` in working directory |
| `IACORRECT_AUTO_REINDEX` | Set to `1` to trigger debounced (2s) background `iacorrect index` on `file.edited` events | Disabled (`0`/unset) |

## Examples

### Slash Commands

- `/iacorrect-search authentication token refresh`
- `/iacorrect-analyze NPE in OrderService.checkout when cart is empty`
- `/iacorrect-index --project backend`

### Tool Calls

```text
iacorrect_search(query="OrderService.checkout", mode="hybrid_graph", top=10)
iacorrect_analyze(issue="Duplicate invoice generated on retry", project="billing", top=12)
iacorrect_index(project="billing", with_deps=true)
iacorrect_stats(project="billing")
```
