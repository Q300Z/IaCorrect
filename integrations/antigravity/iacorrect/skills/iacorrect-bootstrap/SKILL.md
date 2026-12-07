---
name: iacorrect-bootstrap
description: >-
  Automatically configure and initialize IaCorrect on any new or legacy (Git/SVN) project
  without manual user setup. Use when no IaCorrect index exists yet in the workspace.
---

# IaCorrect Autonomous Bootstrap

When `iacorrect.toml`, `.iacorrect/index.db`, or `data/*.db` does not exist yet:

1. **Locate or install `iacorrect`**:
   - Check `.venv/bin/iacorrect`, `command -v iacorrect`, or `~/.local/bin/iacorrect`.
   - If missing, install globally once:
     `uv tool install git+https://github.com/Q300Z/IaCorrect.git`
2. **Detect project layout**:
   - **Single project** (`.git` or `.svn` at root):
     Run `iacorrect index --full --repo . --db .iacorrect/index.db`.
     If `.git` exists, ensure `.iacorrect/` is in `.gitignore`.
   - **Multi-project / linked dependencies** (e.g. sibling `common-lib` + `app-web`):
     Create `iacorrect.toml` defining each `[projects.<name>]` and `depends_on = [...]`, then run:
     `iacorrect index --config iacorrect.toml --all --full`
3. **Verify**:
   Run `iacorrect stats --db .iacorrect/index.db` (or `--config iacorrect.toml --all`) and proceed directly with `iacorrect search` / `iacorrect analyze`.
