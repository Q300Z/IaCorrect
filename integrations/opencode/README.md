# OpenCode Integration for `iacorrect`

Portable OpenCode plugin, slash commands, and skill for [`iacorrect`](https://github.com/iacorrect/iacorrect) codebase search, issue analysis, and indexing.

## Contents

- `.opencode/plugins/iacorrect.ts` — OpenCode v2 plugin (`@opencode/plugin`) : enregistre les 6 outils `iacorrect_bootstrap`, `iacorrect_search`, `iacorrect_analyze`, `iacorrect_index`, `iacorrect_stats` et `iacorrect_query`, et injecte automatiquement les règles IaCorrect « Auto-Bootstrap & Search First » dans les agents OpenCode.
- `.opencode/tool-spec.json` — **Single source of truth** for the 6 tools' arguments (P2-10) : the plugin builds every input schema and allowed-key list from this file; `tests/test_tool_spec.py` (run by `scripts/check_integrations.sh`, step 5) verifies it stays consistent with the CLI parser (`iacorrect.cli.build_parser`) and `references/parameters.md`.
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
| `IACORRECT_ROOT` | Explicit project root — **takes priority over worktree/marker detection** when set (escape hatch for Code Mode, subagents, headless); also pinned into every CLI subprocess by the runner | none (worktree detection) |
| `IACORRECT_DB_PATH` | CLI-level database override, inherited by every subprocess (priority `--db` > env > toml) | none (auto-discovery) |
| `IACORRECT_TIMEOUT_MS` | Per-invocation CLI timeout, in milliseconds | `600000` (10 min) |
| `IACORRECT_EMBEDDING_URL` | Optional OpenAI-compatible embeddings server (GPU) used for vectorization instead of local CPU `fastembed` (priority `--embedding-url` > toml `[embeddings].base_url` > env) | none (CPU `fastembed`) |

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

## Behavior & known pitfalls (GoodFood incident)

The rules below come from a real incident on the **GoodFood** repository, where the
plugin's auto-bootstrap once wrote artifacts at the *wrong* location (a stray
`.iacorrect/` and `iacorrect.toml` appeared in the workspace root instead of the
indexed repo, then were manually cleaned and had to be regenerated). Expected
behavior since the P0-1 / P1-6 / P2-9 hardening:

- **Per-repo indexes**: `iacorrect_bootstrap` (no `deps`) creates the index at
  `<repo_path>/.iacorrect/<repo-name>.db` — next to the indexed repo, never at the
  workspace root when `repo_path` points elsewhere. `.gitignore` is patched
  line-by-line (exact `.iacorrect` / `.iacorrect/` entry) and the change is logged.
- **`deps` workspaces**: the generated `iacorrect.toml` is written next to the
  *main* project (`<repo_path>/iacorrect.toml`) and every path it contains is
  absolute, so project paths resolve identically wherever the CLI runs from.
- **Config follows the target** (P0-1): the CLI resolves `iacorrect.toml` as
  `--config` > `IACORRECT_CONFIG` > toml next to `--repo` > CWD. A tool launched
  outside the analyzed repo picks up that repo's own config without extra flags.
- **Deterministic root** (P1-6): a single resolution point; `IACORRECT_ROOT`
  (when set) wins over marker detection, and the runner pins it into every
  subprocess env so behavior does not depend on the spawn context.
- **Missing index**: `search`/`analyze`/`query`/`stats` answer with an actionable
  message (« lancez iacorrect_bootstrap ») instead of a raw CLI error when no
  index can exist for the resolved root.
- **Embedding identity** (P0-2): an index built with a different embedding model
  fails fast with `EmbeddingModelMismatchError`; pass `--force-reembed` to rebuild.
