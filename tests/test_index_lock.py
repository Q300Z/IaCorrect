"""Machine-wide single-indexation lock (2026-12-18).

Two concurrent index runs would fight over the same GPU/RAM, so ``index_lock``
serialises them with an advisory lock file in the user cache directory.
Covered here: acquire/conflict/stale-takeover/release/reentrancy at the module
level, plus the CLI wiring (``index`` refuses when busy, ``search``'s
auto-refresh skips gracefully instead of failing).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from iacorrect import cli
from iacorrect.config import Settings
from iacorrect.index_lock import (
    MAX_AGE_HOURS,
    IndexRunBusyError,
    IndexRunLock,
    _pid_alive,
    default_lock_path,
)
from iacorrect.indexer import index_repository

_ENV_KEYS = {"IACORRECT_DB_PATH", "IACORRECT_REPO", "IACORRECT_ROOT", "EMBEDDING_MODEL",
             "IACORRECT_INDEX_LOCK"}


class _DeterministicEmbedder:
    """Fast 16-dim deterministic embedder (no ONNX download) for tests."""

    dim = 16

    def __init__(self, model_name: str, cache_dir: Path) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(16)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def _fake_make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
    api_key: str | None = None,
) -> _DeterministicEmbedder:
    return _DeterministicEmbedder(model_name, cache_dir)


def _spawn_sleep() -> subprocess.Popen:
    """Start a helper process that stays alive until terminated."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


def _write_lock(path: Path, pid: int, started_at: str | None = None,
                repo: str = "/holder/repo") -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "pid": pid,
        "host": socket.gethostname(),
        "started_at": started_at or datetime.now(UTC).isoformat(timespec="seconds"),
        "repo": repo,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return payload


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )


def _run(argv: list[str], env_extra: dict[str, str] | None = None) -> tuple[int, str, str]:
    """Run cli.main() with patched argv/env; return (exit_code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    env = {k: v for k, v in os.environ.items() if k not in _ENV_KEYS}
    env["IACORRECT_GPU_SIDECAR"] = "off"  # P1-7 : aucun sidecar lancé pendant les tests
    env.update(env_extra or {})
    with (
        mock.patch.object(sys, "argv", ["iacorrect", *argv]),
        mock.patch.dict(os.environ, env, clear=True),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            cli.main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            return code, out.getvalue(), err.getvalue()
    return 0, out.getvalue(), err.getvalue()


class TestIndexRunLock(unittest.TestCase):
    """Module-level behaviour of the advisory lock file."""

    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        # Nested missing parents: acquire must create them.
        self.lock_path = self.root / "cache" / "iacorrect" / "index.lock"

    def test_acquire_creates_payload(self) -> None:
        lock = IndexRunLock(repo_hint="/my/repo", lock_path=self.lock_path)
        lock.acquire()
        self.addCleanup(lock.release)
        self.assertTrue(self.lock_path.exists())
        payload = json.loads(self.lock_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["pid"], os.getpid())
        self.assertEqual(payload["repo"], "/my/repo")
        self.assertEqual(payload["host"], socket.gethostname())
        # Timestamp must be parseable and recent.
        started = datetime.fromisoformat(payload["started_at"])
        self.assertLess(abs((datetime.now(UTC) - started).total_seconds()), 60)

    def test_release_removes_file(self) -> None:
        lock = IndexRunLock(lock_path=self.lock_path)
        lock.acquire()
        lock.release()
        self.assertFalse(self.lock_path.exists())

    def test_context_manager_releases(self) -> None:
        with IndexRunLock(lock_path=self.lock_path):
            self.assertTrue(self.lock_path.exists())
        self.assertFalse(self.lock_path.exists())

    def test_busy_when_live_holder(self) -> None:
        holder = _spawn_sleep()
        self.addCleanup(lambda: (holder.terminate(), holder.wait()))
        _write_lock(self.lock_path, holder.pid, repo="/other/repo")
        before = self.lock_path.read_text(encoding="utf-8")

        lock = IndexRunLock(lock_path=self.lock_path)
        with self.assertRaises(IndexRunBusyError) as ctx:
            lock.acquire()
        self.assertEqual(ctx.exception.holder["pid"], holder.pid)
        self.assertIn(str(holder.pid), str(ctx.exception))
        # The live holder's lock is untouched.
        self.assertEqual(self.lock_path.read_text(encoding="utf-8"), before)

    def test_dead_holder_taken_over(self) -> None:
        holder = _spawn_sleep()
        pid = holder.pid
        holder.terminate()
        holder.wait()  # reaped → os.kill(pid, 0) now fails
        _write_lock(self.lock_path, pid)

        lock = IndexRunLock(repo_hint="/mine", lock_path=self.lock_path)
        lock.acquire()
        self.addCleanup(lock.release)
        payload = json.loads(self.lock_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["pid"], os.getpid())
        self.assertEqual(payload["repo"], "/mine")

    def test_reentrant_same_pid(self) -> None:
        lock = IndexRunLock(lock_path=self.lock_path)
        lock.acquire()
        lock.acquire()  # nested programmatic call: same PID → allowed
        self.assertTrue(self.lock_path.exists())
        lock.release()
        self.assertTrue(self.lock_path.exists())  # outer acquisition still owns it
        lock.release()
        self.assertFalse(self.lock_path.exists())

    def test_age_cap_takes_over_own_pid(self) -> None:
        # PID is alive (ours!) but the run started beyond MAX_AGE_HOURS → stale.
        started = (datetime.now(UTC) - timedelta(hours=MAX_AGE_HOURS + 1)).isoformat(
            timespec="seconds"
        )
        _write_lock(self.lock_path, os.getpid(), started_at=started)

        lock = IndexRunLock(lock_path=self.lock_path)
        lock.acquire()
        self.addCleanup(lock.release)
        payload = json.loads(self.lock_path.read_text(encoding="utf-8"))
        self.assertLess(
            (datetime.now(UTC) - datetime.fromisoformat(payload["started_at"])).total_seconds(),
            60,
        )

    def test_fresh_corrupt_lock_is_busy(self) -> None:
        # Half-written payload (creator may still be writing): do not steal.
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text("not-json{{{", encoding="utf-8")
        lock = IndexRunLock(lock_path=self.lock_path)
        with self.assertRaises(IndexRunBusyError):
            lock.acquire()

    def test_old_corrupt_lock_taken_over(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text("not-json{{{", encoding="utf-8")
        old = time.time() - 60
        os.utime(self.lock_path, (old, old))

        lock = IndexRunLock(lock_path=self.lock_path)
        lock.acquire()
        self.addCleanup(lock.release)
        payload = json.loads(self.lock_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["pid"], os.getpid())

    def test_release_foreign_lock_is_noop(self) -> None:
        # If the file was replaced by someone else, release must not delete it.
        lock = IndexRunLock(lock_path=self.lock_path)
        lock.acquire()
        _write_lock(self.lock_path, pid=999_999_999, repo="/stolen")
        lock.release()
        self.assertTrue(self.lock_path.exists())


class TestDefaultLockPath(unittest.TestCase):
    def test_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"IACORRECT_INDEX_LOCK": "/tmp/x/y.lock"}):
            self.assertEqual(default_lock_path(), Path("/tmp/x/y.lock"))

    @unittest.skipIf(sys.platform == "win32", "POSIX cache-dir layout")
    def test_xdg_cache_home(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "IACORRECT_INDEX_LOCK"}
        env["XDG_CACHE_HOME"] = "/xdg"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(default_lock_path(), Path("/xdg/iacorrect/index.lock"))


class TestPidAlive(unittest.TestCase):
    def test_current_process(self) -> None:
        self.assertTrue(_pid_alive(os.getpid()))

    def test_invalid_pids(self) -> None:
        self.assertFalse(_pid_alive(0))
        self.assertFalse(_pid_alive(-1))

    def test_dead_process(self) -> None:
        proc = _spawn_sleep()
        proc.terminate()
        proc.wait()
        self.assertFalse(_pid_alive(proc.pid))


class TestCLILockWiring(unittest.TestCase):
    """CLI integration: index refuses when busy, search refresh skips gracefully."""

    def _make_repo(self, root: Path) -> Path:
        repo = root / "repo"
        repo.mkdir()
        (repo / "app.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", "init")
        return repo

    def test_index_refuses_when_lock_busy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = self._make_repo(root)
            db = root / "index.db"
            lock_path = root / "cache" / "index.lock"
            holder = _spawn_sleep()
            self.addCleanup(lambda: (holder.terminate(), holder.wait()))
            _write_lock(lock_path, holder.pid, repo=str(repo))
            before = lock_path.read_text(encoding="utf-8")

            old_cwd = os.getcwd()
            os.chdir(root)  # hermetic: no iacorrect.toml picked up
            try:
                code, _out, err = _run(
                    ["index", "--repo", str(repo), "--db", str(db), "--full"],
                    {"IACORRECT_INDEX_LOCK": str(lock_path), "EMBEDDING_MODEL": "fake-embedder"},
                )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 1, err)
            self.assertIn("déjà en cours", err)
            self.assertIn(str(holder.pid), err)
            self.assertNotIn("Traceback", err)
            # Busy refusal must not touch the holder's lock file.
            self.assertEqual(lock_path.read_text(encoding="utf-8"), before)
            # …nor start an indexation (no DB created).
            self.assertFalse(db.exists())

    def test_index_succeeds_after_stale_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = self._make_repo(root)
            db = root / "index.db"
            lock_path = root / "cache" / "index.lock"
            holder = _spawn_sleep()
            pid = holder.pid
            holder.terminate()
            holder.wait()
            _write_lock(lock_path, pid)

            old_cwd = os.getcwd()
            os.chdir(root)  # hermetic: no iacorrect.toml picked up
            try:
                with mock.patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                    code, out, err = _run(
                        ["index", "--repo", str(repo), "--db", str(db), "--full"],
                        {"IACORRECT_INDEX_LOCK": str(lock_path), "EMBEDDING_MODEL": "fake-embedder"},
                    )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 0, err)
            self.assertTrue(db.exists())
            self.assertIn('"upserted_files"', out)
            # Lock was released cleanly.
            self.assertFalse(lock_path.exists())

    def test_search_refresh_skips_when_lock_busy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = self._make_repo(root)
            db = root / "index.db"
            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=db,
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )
            index_repository(
                settings, full=True, embedder=_DeterministicEmbedder("fake-embedder", settings.cache_dir)
            )
            lock_path = root / "cache" / "index.lock"
            holder = _spawn_sleep()
            self.addCleanup(lambda: (holder.terminate(), holder.wait()))
            _write_lock(lock_path, holder.pid)

            old_cwd = os.getcwd()
            os.chdir(root)  # hermetic: no iacorrect.toml picked up
            try:
                with mock.patch("iacorrect.cli.make_embedder", _fake_make_embedder):
                    code, _out, err = _run(
                        [
                            "search",
                            "alpha",
                            "--mode",
                            "fts",
                            "--repo",
                            str(repo),
                            "--db",
                            str(db),
                            # Lot E : la recherche ne réindexe plus par défaut ;
                            # on force le rafraîchissement pour tester le lock.
                            "--reindex",
                        ],
                        {"IACORRECT_INDEX_LOCK": str(lock_path), "EMBEDDING_MODEL": "fake-embedder"},
                    )
            finally:
                os.chdir(old_cwd)

            self.assertEqual(code, 0, err)
            self.assertIn("rafraîchissement auto de l'index ignoré", err)
            self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()