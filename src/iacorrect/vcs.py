"""VCS abstraction supporting both Git and production-hardened SVN repositories."""

from __future__ import annotations

import logging
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)


@dataclass
class VcsDiff:
    upsert_paths: list[str] = field(default_factory=list)
    deleted_paths: list[str] = field(default_factory=list)
    deleted_dirs: list[str] = field(default_factory=list)


class VcsBackend(Protocol):
    def head_revision(self) -> str: ...
    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool: ...
    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff: ...
    def uncommitted_changes(self) -> VcsDiff: ...
    def cochange_commits(
        self, since_rev: str | None, head_rev: str, max_files: int
    ) -> list[list[str]]: ...


class GitBackend:
    """Git backend using core.quotePath=false for safe UTF-8 paths."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir

    def _run(self, args: list[str]) -> str:
        res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-C", str(self.repo_dir), *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout

    def head_revision(self) -> str:
        return self._run(["rev-parse", "HEAD"]).strip()

    def is_ancestor(self, old_rev: str, new_rev: str) -> bool:
        res = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo_dir),
                "merge-base",
                "--is-ancestor",
                old_rev,
                new_rev,
            ],
            capture_output=True,
        )
        return res.returncode == 0

    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool:
        return not self.is_ancestor(last_rev, head_rev)

    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff:
        out = self._run(["diff", "--name-status", last_rev, head_rev])
        upsert: list[str] = []
        deleted: list[str] = []
        for line in out.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            status = parts[0]
            if status.startswith("D"):
                deleted.append(parts[1])
            elif status.startswith("R") and len(parts) >= 3:
                deleted.append(parts[1])
                upsert.append(parts[2])
            elif status.startswith("C") and len(parts) >= 3:
                upsert.append(parts[2])
            elif len(parts) >= 2:
                upsert.append(parts[1])
        return VcsDiff(upsert_paths=sorted(set(upsert)), deleted_paths=sorted(set(deleted)))

    def uncommitted_changes(self) -> VcsDiff:
        out = self._run(["status", "--porcelain", "-u"])
        upsert: list[str] = []
        deleted: list[str] = []
        for line in out.splitlines():
            if len(line) < 4:
                continue
            code = line[:2]
            path_part = line[3:].strip()
            if " -> " in path_part:
                old_p, new_p = path_part.split(" -> ", 1)
                deleted.append(old_p.strip('"'))
                upsert.append(new_p.strip('"'))
            elif "D" in code:
                deleted.append(path_part.strip('"'))
            else:
                upsert.append(path_part.strip('"'))
        return VcsDiff(upsert_paths=sorted(set(upsert)), deleted_paths=sorted(set(deleted)))

    def cochange_commits(
        self, since_rev: str | None, head_rev: str, max_files: int
    ) -> list[list[str]]:
        rev_range = f"{since_rev}..{head_rev}" if since_rev else head_rev
        out = self._run(
            ["log", "--no-merges", "--name-only", "--pretty=format:COMMIT:%H", rev_range]
        )
        commits: list[list[str]] = []
        current: list[str] = []
        for line in out.splitlines():
            s = line.strip()
            if not s:
                continue
            if s.startswith("COMMIT:"):
                if 2 <= len(set(current)) <= max_files:
                    commits.append(sorted(set(current)))
                current = []
            else:
                current.append(s)
        if 2 <= len(set(current)) <= max_files:
            commits.append(sorted(set(current)))
        return commits


class SvnBackend:
    """Production-hardened Subversion backend (--non-interactive, relative-url, streaming XML)."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._rel_prefix: str | None = None

    def _run(self, args: list[str]) -> str:
        res = subprocess.run(
            ["svn", "--non-interactive", *args],
            cwd=str(self.repo_dir),
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        )
        return res.stdout

    def _relative_prefix(self) -> str:
        if self._rel_prefix is None:
            try:
                raw = self._run(["info", "--show-item", "relative-url"]).strip()
                # e.g. "^/trunk" or "^/app/branches/v2" -> "trunk/" or "app/branches/v2/"
                cleaned = raw.lstrip("^").strip("/")
                self._rel_prefix = f"{cleaned}/" if cleaned else ""
            except Exception:
                self._rel_prefix = "trunk/"
        return self._rel_prefix

    def head_revision(self) -> str:
        return self._run(["info", "--show-item", "revision"]).strip()

    def is_rollback(self, last_rev: str, head_rev: str) -> bool:
        try:
            return int(head_rev) < int(last_rev)
        except ValueError:
            return False

    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool:
        return self.is_rollback(last_rev, head_rev)

    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff:
        if last_rev == head_rev:
            return VcsDiff()
        out = self._run(["diff", "--summarize", "-r", f"{last_rev}:{head_rev}"])
        upsert: list[str] = []
        deleted: list[str] = []
        deleted_dirs: list[str] = []
        for line in out.splitlines():
            if len(line) < 9:
                continue
            status = line[0]
            rel = line[8:].strip().replace("\\", "/")
            if status == "D":
                deleted.append(rel)
                if rel.endswith("/") or (not Path(rel).suffix and "/" in rel):
                    deleted_dirs.append(rel.rstrip("/"))
            elif status in ("A", "M", "R"):
                upsert.append(rel)
        return VcsDiff(
            upsert_paths=sorted(set(upsert)),
            deleted_paths=sorted(set(deleted)),
            deleted_dirs=sorted(set(deleted_dirs)),
        )

    def uncommitted_changes(self) -> VcsDiff:
        out = self._run(["status"])
        upsert: list[str] = []
        deleted: list[str] = []
        for line in out.splitlines():
            if len(line) < 9:
                continue
            status = line[0]
            rel = line[8:].strip().replace("\\", "/")
            if status in ("D", "!"):
                deleted.append(rel)
            elif status in ("A", "M", "R", "C", "?"):
                upsert.append(rel)
        return VcsDiff(upsert_paths=sorted(set(upsert)), deleted_paths=sorted(set(deleted)))

    def cochange_commits(
        self, since_rev: str | None, head_rev: str, max_files: int
    ) -> list[list[str]]:
        start = str(int(since_rev) + 1) if since_rev else "1"
        if int(start) > int(head_rev):
            return []
        prefix = self._relative_prefix()
        proc = subprocess.Popen(
            [
                "svn",
                "--non-interactive",
                "log",
                "-v",
                "--xml",
                "--limit",
                "5000",
                "-r",
                f"{head_rev}:{start}",
            ],
            cwd=str(self.repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        commits: list[list[str]] = []
        assert proc.stdout is not None
        try:
            for _event, elem in ET.iterparse(proc.stdout, events=("end",)):
                if elem.tag == "logentry":
                    paths: list[str] = []
                    for p_elem in elem.findall("./paths/path"):
                        if p_elem.get("kind") == "dir" or not p_elem.text:
                            continue
                        raw = p_elem.text.lstrip("/")
                        if prefix and raw.startswith(prefix):
                            raw = raw[len(prefix) :]
                        elif raw.startswith("trunk/"):
                            raw = raw[len("trunk/") :]
                        paths.append(raw)
                    uniq = sorted(set(paths))
                    if 2 <= len(uniq) <= max_files:
                        commits.append(uniq)
                    elem.clear()
        finally:
            proc.wait()
            if proc.returncode != 0:
                err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                raise RuntimeError(f"svn log failed: {err}")
        return commits


class NoVcsBackend:
    """Filesystem fallback when a directory has no .git/.svn or has an unborn Git HEAD."""

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir

    def head_revision(self) -> str:
        return "no-vcs"

    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool:
        return last_rev != "no-vcs"

    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff:
        return VcsDiff()

    def uncommitted_changes(self) -> VcsDiff:
        return VcsDiff()

    def cochange_commits(
        self, since_rev: str | None, head_rev: str, max_files: int
    ) -> list[list[str]]:
        return []


def detect_vcs(repo_dir: Path, allow_no_vcs: bool = True) -> VcsBackend:
    """Return GitBackend, SvnBackend, or NoVcsBackend fallback for plain/unborn directories."""
    if not repo_dir.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
    if (repo_dir / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
        )
        if res.returncode == 0:
            return GitBackend(repo_dir)
        logger.warning(
            "Git repository at %s has no commits (unborn HEAD); using filesystem fallback.",
            repo_dir,
        )
        return NoVcsBackend(repo_dir)
    cur = repo_dir.resolve()
    while True:
        if (cur / ".svn").exists():
            return SvnBackend(repo_dir)
        if cur.parent == cur:
            break
        cur = cur.parent
    if allow_no_vcs:
        logger.warning("No .git or .svn detected at %s; using filesystem fallback.", repo_dir)
        return NoVcsBackend(repo_dir)
    raise RuntimeError(f"Unsupported repository (neither .git nor .svn): {repo_dir}")
