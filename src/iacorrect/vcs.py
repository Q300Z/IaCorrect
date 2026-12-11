"""VCS abstraction supporting both Git and production-hardened SVN repositories.

Backends are registered in :data:`BACKENDS` (add a VCS = one class + one entry)
and expose their capabilities (``name``, ``cochange_limit``) so callers can
introspect them. Every backend implements ``repository_identity()``: a stable
string identifying the checkout (repo URL / working-copy root + branch path).
Comparing it across runs detects ``svn switch`` and repository swaps, which
revision numbers alone cannot (SVN revisions are global and monotonic).
"""

from __future__ import annotations

import logging
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)

# svn log --limit: co-change history beyond this many revisions is truncated
# (silently). Exposed via SvnBackend.cochange_limit so callers can introspect.
COCHANGE_LOG_LIMIT = 5000


class VcsError(RuntimeError):
    """VCS command failure, always carrying the failing command (and stderr)."""


def _run_checked(cmd: list[str], *, cwd: str | None = None) -> str:
    """Run a VCS command; on failure raise VcsError with command + stderr context."""
    try:
        res = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        )
    except FileNotFoundError as exc:
        raise VcsError(f"{cmd[0]} is not installed or not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        detail = f": {stderr}" if stderr else ""
        raise VcsError(f"command failed: {' '.join(cmd)}{detail}") from exc
    return res.stdout


@dataclass
class VcsDiff:
    upsert_paths: list[str] = field(default_factory=list)
    deleted_paths: list[str] = field(default_factory=list)
    deleted_dirs: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CommitRecord:
    """One historical commit: identity, message (the 'change intent') and touched files."""

    hash: str
    message: str
    committed_at: str
    files: tuple[str, ...]


class VcsBackend(Protocol):
    name: str
    #: Max revisions considered for co-change (None = unlimited).
    cochange_limit: int | None

    def head_revision(self) -> str: ...
    def repository_identity(self) -> str: ...
    def needs_full_rebuild(self, last_rev: str, head_rev: str) -> bool: ...
    def diff_since(self, last_rev: str, head_rev: str) -> VcsDiff: ...
    def uncommitted_changes(self) -> VcsDiff: ...
    def cochange_commits(
        self, since_rev: str | None, head_rev: str, max_files: int
    ) -> list[list[str]]: ...
    def commit_log(self, since_rev: str | None, head_rev: str) -> list[CommitRecord]: ...


class GitBackend:
    """Git backend using core.quotePath=false for safe UTF-8 paths."""

    name = "git"
    cochange_limit: int | None = None  # no truncation: full rev-range log

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._identity: str | None = None

    def _run(self, args: list[str]) -> str:
        return _run_checked(["git", "-c", "core.quotePath=false", "-C", str(self.repo_dir), *args])

    def head_revision(self) -> str:
        return self._run(["rev-parse", "HEAD"]).strip()

    def repository_identity(self) -> str:
        """Stable identity: origin remote URL, else the git common dir path.

        Branch changes are already caught by merge-base ancestry; this guards
        against pointing the index at a different repository.
        """
        if self._identity is None:
            try:
                url = self._run(["remote", "get-url", "origin"]).strip()
            except VcsError:
                url = ""
            if url:
                self._identity = f"git:{url}"
            else:
                common = self._run(["rev-parse", "--git-common-dir"]).strip()
                common_path = Path(common)
                if not common_path.is_absolute():
                    common_path = self.repo_dir / common_path
                self._identity = f"git:{common_path.resolve()}"
        return self._identity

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
        return not self.is_ancestor(last_rev, new_rev=head_rev)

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

    def commit_log(self, since_rev: str | None, head_rev: str) -> list[CommitRecord]:
        """Full commit history (merges excluded) as (hash, message, date, files).

        ``since_rev`` bounds the walk (``since..head``); ``None`` walks everything.
        The message is the commit *subject* — the textual formulation of the
        change intent, which is what the ``vec_commits`` space indexes.
        """
        rev_range = f"{since_rev}..{head_rev}" if since_rev else head_rev
        out = self._run(
            [
                "log",
                "--no-merges",
                "--name-only",
                "--pretty=format:COMMIT:%H\x1f%aI\x1f%s",
                rev_range,
            ]
        )
        records: list[CommitRecord] = []
        cur: tuple[str, str, str] | None = None
        files: list[str] = []

        def flush() -> None:
            nonlocal cur, files
            if cur is not None:
                records.append(CommitRecord(cur[0], cur[2], cur[1], tuple(files)))
            cur, files = None, []

        for line in out.splitlines():
            if not line.strip():
                continue
            if line.startswith("COMMIT:"):
                flush()
                parts = line[len("COMMIT:") :].split("\x1f")
                if len(parts) >= 3:
                    cur = (parts[0], parts[1], parts[2])
                elif len(parts) == 1:
                    cur = (parts[0], "", "")
            elif cur is not None:
                files.append(line.strip())
        flush()
        return records


class SvnBackend:
    """Production-hardened Subversion backend (--non-interactive, relative-url, streaming XML)."""

    name = "svn"
    cochange_limit: int | None = COCHANGE_LOG_LIMIT

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir
        self._rel_prefix: str | None = None
        self._identity: str | None = None

    def _run(self, args: list[str]) -> str:
        return _run_checked(["svn", "--non-interactive", *args], cwd=str(self.repo_dir))

    def _relative_prefix(self) -> str:
        if self._rel_prefix is None:
            try:
                raw = self._run(["info", "--show-item", "relative-url"]).strip()
                # e.g. "^/trunk" or "^/app/branches/v2" -> "trunk/" or "app/branches/v2/"
                cleaned = raw.lstrip("^").strip("/")
                self._rel_prefix = f"{cleaned}/" if cleaned else ""
            except VcsError:
                self._rel_prefix = "trunk/"
        return self._rel_prefix

    def head_revision(self) -> str:
        return self._run(["info", "--show-item", "revision"]).strip()

    def repository_identity(self) -> str:
        """Stable identity of the working copy: repository root + branch path.

        ``svn switch`` moves the working copy to another branch WITHOUT changing
        the (global, monotonic) revision number, so comparing revisions alone
        can never detect it. The identity combines ``repos-root-url`` and
        ``relative-url``: any switch or repo swap changes it.
        """
        if self._identity is None:
            root = self._run(["info", "--show-item", "repos-root-url"]).strip()
            rel = self._run(["info", "--show-item", "relative-url"]).strip().lstrip("^").strip("/")
            self._identity = f"svn:{root}|{rel}"
        return self._identity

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
                str(COCHANGE_LOG_LIMIT),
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
                raise VcsError(f"svn log failed: {err}")
        return commits

    def commit_log(self, since_rev: str | None, head_rev: str) -> list[CommitRecord]:
        """Revision history as CommitRecord list (SVN 'hash' = revision number)."""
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
                str(COCHANGE_LOG_LIMIT),
                "-r",
                f"{head_rev}:{start}",
            ],
            cwd=str(self.repo_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        records: list[CommitRecord] = []
        assert proc.stdout is not None
        try:
            for _event, elem in ET.iterparse(proc.stdout, events=("end",)):
                if elem.tag != "logentry":
                    continue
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
                rev_elem = elem.find("rev")
                msg_elem = elem.find("msg")
                date_elem = elem.find("date")
                rev = rev_elem.text.strip() if rev_elem is not None and rev_elem.text else ""
                msg = (msg_elem.text or "").strip() if msg_elem is not None else ""
                date = date_elem.text.strip() if date_elem is not None and date_elem.text else ""
                if rev:
                    records.append(
                        CommitRecord(rev, msg, date, tuple(sorted(set(paths))))
                    )
                elem.clear()
        finally:
            proc.wait()
            if proc.returncode != 0:
                err = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
                raise VcsError(f"svn log failed: {err}")
        return records


class NoVcsBackend:
    """Filesystem fallback when a directory has no .git/.svn or has an unborn Git HEAD."""

    name = "no-vcs"
    cochange_limit: int | None = None

    def __init__(self, repo_dir: Path) -> None:
        self.repo_dir = repo_dir

    def head_revision(self) -> str:
        return "no-vcs"

    def repository_identity(self) -> str:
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

    def commit_log(self, since_rev: str | None, head_rev: str) -> list[CommitRecord]:
        return []


#: Registry of available backends, keyed by declared name (toml ``vcs =``).
BACKENDS: dict[str, type] = {
    "git": GitBackend,
    "svn": SvnBackend,
}


def detect_vcs(repo_dir: Path, allow_no_vcs: bool = True, expected: str = "auto") -> VcsBackend:
    """Return GitBackend, SvnBackend, or NoVcsBackend fallback for plain/unborn directories.

    ``expected`` carries the backend declared in configuration (toml ``vcs =``).
    Detection always wins (it reflects reality), but a mismatch is logged as a
    warning so misdeclarations surface instead of being silently ignored.
    """
    if not repo_dir.is_dir():
        raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")

    def _warn_expected_mismatch() -> None:
        if expected not in ("auto", "") and backend.name != expected:
            logger.warning(
                "Configuration declares vcs = %r but %s detected at %s; using detected backend.",
                expected,
                backend.name,
                repo_dir,
            )

    backend: VcsBackend
    if (repo_dir / ".git").exists():
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
        )
        if res.returncode == 0:
            backend = GitBackend(repo_dir)
        else:
            logger.warning(
                "Git repository at %s has no commits (unborn HEAD); using filesystem fallback.",
                repo_dir,
            )
            backend = NoVcsBackend(repo_dir)
            _warn_expected_mismatch()
            return backend
    else:
        backend = NoVcsBackend(repo_dir)
        cur = repo_dir.resolve()
        while True:
            if (cur / ".svn").exists():
                backend = SvnBackend(repo_dir)
                break
            if cur.parent == cur:
                break
            cur = cur.parent
        if isinstance(backend, NoVcsBackend):
            if allow_no_vcs:
                logger.warning(
                    "No .git or .svn detected at %s; using filesystem fallback.", repo_dir
                )
            else:
                raise RuntimeError(f"Unsupported repository (neither .git nor .svn): {repo_dir}")

    _warn_expected_mismatch()
    return backend
