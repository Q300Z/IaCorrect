"""Single-run guard for indexing: one indexation at a time per machine.

Two concurrent ``iacorrect index`` runs (two terminals, the OpenCode/Antigravity
post-edit hook firing while a manual index is in progress, …) would fight over
the same GPU embedder and host RAM. This module provides an advisory lock file
that serialises index runs machine-wide:

- the lock lives in the user's cache directory (``$XDG_CACHE_HOME/iacorrect/``,
  ``%LOCALAPPDATA%\\iacorrect\\`` on Windows), overridable via the
  ``IACORRECT_INDEX_LOCK`` environment variable (used by the tests);
- acquisition is atomic (``O_CREAT | O_EXCL``) and the payload records the
  holder PID, hostname, start time and target repo;
- a lock whose holder process is dead (or older than :data:`MAX_AGE_HOURS`)
  is considered stale and is replaced, so a crash never wedges indexing;
- re-acquisition by the same PID is allowed (nested programmatic calls).

The lock is advisory: it protects against accidental double-runs, not against
a determined parallel writer bypassing the CLI.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

#: Hard safety net: a lock older than this is taken over even if its PID
#: looks alive (PID reuse by an unrelated process after a very long run).
MAX_AGE_HOURS = 24.0

#: Acquisition retries after stealing a stale/corrupt lock (another process
#: may steal it first).
_MAX_TAKEOVER_RETRIES = 5

#: A payload that fails to parse but whose file was touched less than this
#: many seconds ago is treated as "holder still writing" → retry, not steal.
_FRESH_WRITE_WINDOW_S = 5.0


class IndexRunBusyError(RuntimeError):
    """Raised when another live indexing run owns the lock.

    Attributes carry the holder details so the CLI can print an actionable
    message (PID to watch, host, start time, repo).
    """

    def __init__(self, holder: dict | None, lock_path: Path) -> None:
        self.holder = holder or {}
        self.lock_path = lock_path
        super().__init__(self._describe())

    def _describe(self) -> str:
        holder = self.holder
        pid = holder.get("pid")
        host = holder.get("host") or "?"
        started = holder.get("started_at") or "?"
        repo = holder.get("repo") or "?"
        detail = f"PID {pid}, hôte {host}, démarré {started}, repo {repo}" if pid else "?"
        return (
            "Une indexation est déjà en cours sur cette machine — une seule à la "
            f"fois (GPU/RAM partagés).\n  Détenteur : {detail}\n  Verrou : {self.lock_path}\n"
            "  → Patientez la fin de l'indexation en cours ; le verrou est récupéré "
            "automatiquement si son processus est mort."
        )


def default_lock_path() -> Path:
    """Machine-wide lock file location (user cache dir, env-overridable)."""
    override = os.getenv("IACORRECT_INDEX_LOCK")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.getenv("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
    else:
        xdg = os.getenv("XDG_CACHE_HOME")
        root = Path(xdg) if xdg else Path.home() / ".cache"
    return root / "iacorrect" / "index.lock"


def _pid_alive(pid: int) -> bool:
    """Best-effort process liveness check (fail-safe: unknown → alive)."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists but owned by another user
    except OSError:
        return True  # unknown: assume alive rather than steal a live lock
    return True


def _win_pid_alive(pid: int) -> bool:
    """Windows liveness via kernel32 (no external dependency)."""
    try:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        ERROR_INVALID_PARAMETER = 87
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # A failed OpenProcess with ERROR_INVALID_PARAMETER means no such
            # process; any other failure is inconclusive → assume alive.
            return kernel32.GetLastError() != ERROR_INVALID_PARAMETER
        try:
            code = wintypes.DWORD()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return True


def _read_holder(path: Path) -> dict | None:
    """Parse the lock payload; None when absent, unreadable or corrupt."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    if not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _is_stale(holder: dict | None, path: Path) -> bool:
    """A lock is stale when its holder process is gone or its age is capped."""
    if holder is None:
        # Corrupt or half-written: only steal it when it is not "fresh"
        # (the creating process may still be writing its payload).
        try:
            age = time.time() - path.stat().st_mtime
        except OSError:
            return True  # vanished between checks → retry creation
        return age >= _FRESH_WRITE_WINDOW_S
    try:
        started = datetime.fromisoformat(str(holder.get("started_at", "")))
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        age_hours = (datetime.now(UTC) - started).total_seconds() / 3600.0
        if age_hours > MAX_AGE_HOURS:
            return True
    except ValueError:
        pass  # unparseable timestamp: rely on the PID only
    return not _pid_alive(int(holder.get("pid") or 0))


class IndexRunLock:
    """Context manager serialising index runs machine-wide.

    Usage::

        with IndexRunLock(repo_hint=str(settings.repo_dir)):
            index_repository(...)

    Raises :class:`IndexRunBusyError` when another live run holds the lock.
    Re-acquisition by the same PID (nested calls) is allowed; the file is
    removed only when the outermost acquisition releases.
    """

    def __init__(self, repo_hint: str = "", lock_path: Path | None = None) -> None:
        self.repo_hint = repo_hint
        self.lock_path = Path(lock_path) if lock_path is not None else default_lock_path()
        self._depth = 0

    # -- acquisition ---------------------------------------------------------

    def acquire(self) -> None:
        """Take the lock, replacing stale locks; raise when busy."""
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        my_pid = os.getpid()
        for _attempt in range(_MAX_TAKEOVER_RETRIES + 1):
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                holder = _read_holder(self.lock_path)
                if (
                    holder is not None
                    and int(holder.get("pid") or -1) == my_pid
                    and not _is_stale(holder, self.lock_path)
                ):
                    # Re-entrant acquisition by our own process. A stale lock
                    # carrying our PID (reuse after a long interval) falls
                    # through to the takeover logic below.
                    self._depth += 1
                    return
                if not _is_stale(holder, self.lock_path):
                    raise IndexRunBusyError(holder, self.lock_path) from None
                # Stale (or corrupt-and-old): steal it and retry creation.
                with suppress(FileNotFoundError):
                    self.lock_path.unlink()  # someone else stole it first → loop retries
                continue
            except OSError as exc:
                raise RuntimeError(
                    f"Verrou d'indexation inacceptable : {self.lock_path} ({exc})"
                ) from exc
            try:
                payload = {
                    "pid": my_pid,
                    "host": socket.gethostname(),
                    "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "repo": self.repo_hint,
                }
                os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            finally:
                os.close(fd)
            self._depth = 1
            return
        raise IndexRunBusyError(_read_holder(self.lock_path), self.lock_path)

    def release(self) -> None:
        """Release the lock when the outermost acquisition ends."""
        if self._depth <= 1:
            self._depth = 0
            try:
                holder = _read_holder(self.lock_path)
                if holder is None or int(holder.get("pid") or -1) == os.getpid():
                    self.lock_path.unlink()
            except FileNotFoundError:
                pass
        else:
            self._depth -= 1

    # -- context manager -----------------------------------------------------

    def __enter__(self) -> IndexRunLock:
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()