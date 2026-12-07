# IaCorrect Workspace Rules

- **Auto-Bootstrap**: If no IaCorrect index (`iacorrect.toml`, `.iacorrect/index.db`, or `data/*.db`) exists in the workspace, activate skill `iacorrect-bootstrap` and initialize it automatically on your first exploration task—never ask the user to run setup commands manually.
- **Search First**: Whenever an IaCorrect index is present, run `iacorrect search "<query>" --mode hybrid_graph --top 10` or `iacorrect analyze "<issue>"` before performing broad recursive `grep` or directory scans.
- **Auto-Sync**: The `PostToolUse` hook automatically keeps the index up to date after `write_file` / `edit_file`.
