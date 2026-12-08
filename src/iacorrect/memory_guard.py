"""Cross-platform RAM protection and watchdog to prevent host OOM freezes."""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from iacorrect.config import Settings

_MIB = 1024 * 1024


class MemoryLimitExceeded(MemoryError):
    """Raised when process RSS or host available RAM violates MemoryGuard limits."""


def get_system_memory_bytes() -> tuple[int, int]:
    """Return (total_bytes, available_bytes) for the host OS."""
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals: dict[str, int] = {}
        try:
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if ":" not in line:
                    continue
                key, rest = line.split(":", 1)
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    vals[key] = int(parts[0]) * 1024
        except OSError:
            vals = {}
        total = vals.get("MemTotal", 0)
        avail = vals.get("MemAvailable", 0)
        if avail == 0 and total > 0:
            avail = vals.get("MemFree", 0) + vals.get("Buffers", 0) + vals.get("Cached", 0)
        if total > 0:
            return total, avail

    if sys.platform == "win32":
        try:

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
                return int(stat.ullTotalPhys), int(stat.ullAvailPhys)
        except Exception:
            pass

    if hasattr(os, "sysconf"):
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            phys_pages = os.sysconf("SC_PHYS_PAGES")
            if page_size > 0 and phys_pages > 0:
                total = int(page_size) * int(phys_pages)
                return total, total
        except (ValueError, OSError):
            pass

    return 0, 0


def get_process_rss_bytes() -> int:
    """Return current process resident set size (RSS) in bytes."""
    status_file = Path("/proc/self/status")
    if status_file.is_file():
        try:
            for line in status_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("VmRSS:"):
                    parts = line.split(":", 1)[1].strip().split()
                    if parts and parts[0].isdigit():
                        return int(parts[0]) * 1024
        except OSError:
            pass

    if sys.platform == "win32":
        try:

            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    # SIZE_T : 8 octets sur Windows x64 (c_ulong = 4 → désalignement
                    # de tous les champs suivants et cb refusé par l'API)
                    ("cb", ctypes.c_size_t),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(_PROCESS_MEMORY_COUNTERS)
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
            # Pseudo-handle : restype c_void_p pour ne pas tronquer en int 32 bits
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(_PROCESS_MEMORY_COUNTERS),
                ctypes.c_ulong,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_bool
            handle = kernel32.GetCurrentProcess()
            if handle and psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(counters), counters.cb
            ):
                return int(counters.WorkingSetSize)
        except Exception:
            pass

    try:
        import resource

        ru_maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(ru_maxrss) if sys.platform == "darwin" else int(ru_maxrss) * 1024
    except Exception:
        return 0


class MemoryGuard:
    """Cooperative & background-thread RAM watchdog protecting the host from OOM freezes."""

    def __init__(
        self,
        max_ram_mb: int | None = None,
        max_ram_percent: float = 70.0,
        min_free_ram_mb: int = 1024,
        check_interval_s: float = 0.5,
        hard_kill: bool = True,
        _mem_provider: Callable[[], tuple[int, int]] = get_system_memory_bytes,
        _rss_provider: Callable[[], int] = get_process_rss_bytes,
        _kill_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.max_ram_mb = max_ram_mb
        self.max_ram_percent = max_ram_percent
        self.min_free_ram_mb = min_free_ram_mb
        self.check_interval_s = max(0.02, check_interval_s)
        self.hard_kill = hard_kill
        self._mem_provider = _mem_provider
        self._rss_provider = _rss_provider
        self._kill_fn = _kill_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.breach_reason: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings, hard_kill: bool = True) -> MemoryGuard:
        """Build a MemoryGuard configured from Settings."""
        return cls(
            max_ram_mb=settings.max_ram_mb,
            max_ram_percent=settings.max_ram_percent,
            min_free_ram_mb=settings.min_free_ram_mb,
            hard_kill=hard_kill,
        )

    def effective_rss_limit_bytes(self, total_bytes: int) -> int:
        """Compute effective process RSS limit in bytes from percent and/or explicit MB cap."""
        pct_cap = (
            int(total_bytes * (self.max_ram_percent / 100.0))
            if total_bytes > 0 and self.max_ram_percent > 0
            else 0
        )
        abs_cap = self.max_ram_mb * _MIB if self.max_ram_mb and self.max_ram_mb > 0 else 0
        if pct_cap > 0 and abs_cap > 0:
            return min(pct_cap, abs_cap)
        return pct_cap or abs_cap

    def evaluate(self) -> str | None:
        """Return a breach description string if memory limits are violated, else None."""
        total, avail = self._mem_provider()
        rss = self._rss_provider()
        rss_limit = self.effective_rss_limit_bytes(total)
        min_free = max(0, self.min_free_ram_mb) * _MIB

        if rss_limit > 0 and rss > rss_limit:
            return (
                f"Process RSS {rss / _MIB:.0f} MiB exceeds limit {rss_limit / _MIB:.0f} MiB "
                f"(host available: {avail / _MIB:.0f} / {total / _MIB:.0f} MiB)"
            )
        if total > 0 and min_free > 0 and avail < min_free:
            return (
                f"Host available RAM {avail / _MIB:.0f} MiB dropped below safety floor "
                f"{min_free / _MIB:.0f} MiB (process RSS: {rss / _MIB:.0f} MiB)"
            )
        return None

    def check_now(self, context: str = "") -> None:
        """Cooperatively check RAM limits and raise MemoryLimitExceeded if breached."""
        reason = self.evaluate()
        if reason is not None:
            self.breach_reason = reason
            prefix = f"[{context}] " if context else ""
            raise MemoryLimitExceeded(f"{prefix}{reason}")

    @staticmethod
    def _default_kill(reason: str) -> None:
        msg = f"\n[IaCorrect MEMORY GUARD] Process terminated to prevent system OOM freeze: {reason}\n"
        with contextlib.suppress(OSError):
            os.write(2, msg.encode("utf-8", errors="replace"))
        if sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.kill(os.getpid(), signal.SIGKILL)
        os._exit(137)

    def _watch_loop(self) -> None:
        while not self._stop_event.wait(self.check_interval_s):
            reason = self.evaluate()
            if reason is not None:
                self.breach_reason = reason
                if self.hard_kill:
                    kill_handler = self._kill_fn or self._default_kill
                    kill_handler(reason)
                return

    def start(self) -> None:
        """Start the background daemon watchdog thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._watch_loop,
            name="iacorrect-memory-guard",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the background daemon watchdog thread."""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def __enter__(self) -> MemoryGuard:
        self.check_now("startup")
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
