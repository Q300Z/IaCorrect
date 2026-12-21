---
name: iacorrect-bootstrap
description: >-
  Automatically configure and initialize IaCorrect on any new or legacy (Git/SVN) project
  without manual user setup. Use when no IaCorrect index exists yet in the workspace.
---

# IaCorrect Autonomous Bootstrap

When `iacorrect.toml`, `.iacorrect/*.db`, or `data/*.db` does not exist yet:

1. **Locate or install `iacorrect`**:
   - Check `.venv/bin/iacorrect`, `command -v iacorrect`, or `~/.local/bin/iacorrect`.
   - If missing, install globally once. **Preferred** when an IaCorrect checkout is
     available locally (e.g. a sibling directory or a monorepo): install from it so you
     get the exact code you have —
     `uv tool install --editable <path/to/IaCorrect>` (what `scripts/setup_integrations.sh` does).
   - Otherwise install from GitHub main:
     `uv tool install git+https://github.com/Q300Z/IaCorrect.git` — note this pulls
     whatever is pushed on `main`; local unpushed fixes are **not** included.
2. **Detect project layout**:
   - **Single project** (`.git` or `.svn` at root):
     Run `iacorrect index --full --repo .` — the index is created at
     `.iacorrect/<project-name>.db` (2026-12-21 naming convention; no `--db`
     needed). If `.git` exists, ensure `.iacorrect/` is in `.gitignore`.
   - **Multi-project / linked dependencies or continuity across disks** (e.g. `common-lib` + `app-web`, or `backend` on disk A + `frontend` on disk B):
     Create or update `iacorrect.toml` defining each `[projects.<name>]` with its relative or **absolute** `path` (even on another disk/mount) and `depends_on = [...]` (e.g. `frontend` with `depends_on = ["backend"]`), then run:
     `iacorrect index --config iacorrect.toml --all --full`
3. **Verify**:
   Run `iacorrect stats --repo .` (resolves `.iacorrect/<project-name>.db` by
   convention; or `--config iacorrect.toml --all`) and proceed directly with `iacorrect search` / `iacorrect analyze`.
