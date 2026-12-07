"""Path-hardened filesystem helpers for repository inspection."""

from __future__ import annotations

from pathlib import Path

from iacorrect.extractors import read_text_robust


def safe_resolve(repo_dir: Path, rel_path: str) -> Path | None:
    """Resolve rel_path strictly inside repo_dir, blocking empty, absolute, '..' and external symlinks."""
    if not rel_path or not rel_path.strip():
        return None
    if rel_path.startswith(("/", "\\")):
        return None
    candidate = Path(rel_path)
    if candidate.is_absolute() or ".." in candidate.parts:
        return None
    root = repo_dir.resolve()
    target = (root / candidate).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


def read_source_slice(
    repo_dir: Path,
    file_path: str,
    start_line: int,
    end_line: int,
    max_lines: int = 150,
) -> tuple[str, int, int]:
    """Read numbered lines safely inside repo_dir, returning (text, actual_start, actual_end)."""
    full = safe_resolve(repo_dir, file_path)
    if full is None:
        return f"<access denied: invalid path '{file_path}'>", 0, 0
    if not full.is_file():
        return f"<file missing: {file_path}>", 0, 0
    lines = read_text_robust(full).splitlines()
    if not lines:
        return "<empty file>", 0, 0
    s = max(1, start_line)
    e = min(len(lines), end_line, s + max_lines - 1)
    if s > len(lines):
        return f"<start_line {s} > file length {len(lines)}>", 0, 0
    numbered = [f"{idx}: {lines[idx - 1]}" for idx in range(s, e + 1)]
    if e < min(len(lines), end_line):
        numbered.append(f"... (truncated at line {e} of {end_line})")
    return "\n".join(numbered), s, e
