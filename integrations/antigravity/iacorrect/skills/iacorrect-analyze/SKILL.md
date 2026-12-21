---
name: iacorrect-analyze
description: Run end-to-end issue analysis with IaCorrect to retrieve relevant code context and diagnose bugs or feature requests.
---

# IaCorrect Analyze

Use this skill when triaging a bug report, stack trace, or feature request in an IaCorrect-indexed workspace.

## Steps

1. Resolve the CLI binary: prefer `.venv/bin/iacorrect` if present, otherwise `iacorrect`.
2. Pass the issue description to `iacorrect analyze` (candidate-file count
   comes from `iacorrect.toml` — `[analyze].top`):
   ```bash
   .venv/bin/iacorrect analyze "<issue description>"
   ```
3. Useful options:
   - `--project <name> --with-deps` (always include `--with-deps` when `iacorrect.toml` links related projects via `depends_on`, such as frontend + backend across different disks) or `--all`.
   - `--top <N>` to adjust how many candidate files are included in the analysis context.
4. Review the ranked files and diagnosis before editing code.
