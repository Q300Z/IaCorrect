"""VCS hardening tests: repository identity (svn switch guard), backend registry,
capabilities introspection, contextual errors, and expected-backend consistency.

Root-cause fix verified here: SVN revision numbers are global and monotonic, so
`svn switch` (branch change) was NEVER detected by revision comparison — the
index silently kept the old branch. `repository_identity()` (repo root +
relative-url for svn, origin URL / git dir for git) closes that gap; the
indexer forces a full rebuild when it changes between runs.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from iacorrect.vcs import (
    BACKENDS,
    COCHANGE_LOG_LIMIT,
    GitBackend,
    NoVcsBackend,
    SvnBackend,
    VcsError,
    _run_checked,
    detect_vcs,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class TestRepositoryIdentity(unittest.TestCase):
    def test_git_identity_points_at_repository(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "t@t")
            _git(repo, "config", "user.name", "T")
            (repo / "A.java").write_text("class A {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            backend = GitBackend(repo)
            identity = backend.repository_identity()
            self.assertTrue(identity.startswith("git:"))
            self.assertIn(".git", identity)
            # Cached: same object returned without new subprocess calls
            self.assertEqual(identity, backend.repository_identity())

    def test_svn_identity_combines_repo_root_and_relative_url(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".svn").mkdir()
            backend = SvnBackend(Path(td))

            def fake_run(cmd, **kwargs):
                res = MagicMock()
                if "repos-root-url" in cmd:
                    res.stdout = "https://svn.example.org/repo\n"
                elif "relative-url" in cmd:
                    res.stdout = "^/branches/v2\n"
                else:
                    res.stdout = ""
                return res

            with patch("iacorrect.vcs.subprocess.run", side_effect=fake_run):
                identity = backend.repository_identity()
            self.assertEqual(identity, "svn:https://svn.example.org/repo|branches/v2")

    def test_no_vcs_identity_is_stable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(NoVcsBackend(Path(td)).repository_identity(), "no-vcs")


class TestRegistryAndCapabilities(unittest.TestCase):
    def test_backends_registry(self) -> None:
        self.assertEqual(set(BACKENDS), {"git", "svn"})
        self.assertIs(BACKENDS["git"], GitBackend)
        self.assertIs(BACKENDS["svn"], SvnBackend)

    def test_capabilities_exposed(self) -> None:
        self.assertIsNone(GitBackend.cochange_limit)  # no truncation
        self.assertEqual(SvnBackend.cochange_limit, COCHANGE_LOG_LIMIT)
        self.assertIsNone(NoVcsBackend.cochange_limit)
        self.assertEqual(GitBackend.name, "git")
        self.assertEqual(SvnBackend.name, "svn")
        self.assertEqual(NoVcsBackend.name, "no-vcs")


class TestExpectedBackendConsistency(unittest.TestCase):
    def test_mismatch_is_warned_but_detection_wins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "t@t")
            _git(repo, "config", "user.name", "T")
            (repo / "A.java").write_text("class A {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            with self.assertLogs("iacorrect.vcs", level=logging.WARNING) as cm:
                backend = detect_vcs(repo, expected="svn")
            self.assertIsInstance(backend, GitBackend)
            self.assertTrue(any("vcs = 'svn'" in m for m in cm.output))

    def test_match_is_silent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "t@t")
            _git(repo, "config", "user.name", "T")
            (repo / "A.java").write_text("class A {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            with self.assertNoLogs("iacorrect.vcs", level=logging.WARNING):
                detect_vcs(repo, expected="git")


class TestContextualErrors(unittest.TestCase):
    def test_called_process_error_carries_command_and_stderr(self) -> None:
        err = subprocess.CalledProcessError(
            128, ["git", "rev-parse", "HEAD"], stderr="fatal: bad one"
        )
        with (
            patch("iacorrect.vcs.subprocess.run", side_effect=err),
            self.assertRaises(VcsError) as ctx,
        ):
            _run_checked(["git", "rev-parse", "HEAD"])
        self.assertIn("git rev-parse HEAD", str(ctx.exception))
        self.assertIn("fatal: bad one", str(ctx.exception))

    def test_missing_binary_raises_vcs_error(self) -> None:
        with (
            patch("iacorrect.vcs.subprocess.run", side_effect=FileNotFoundError()),
            self.assertRaises(VcsError) as ctx,
        ):
            _run_checked(["svn", "info"])
        self.assertIn("svn is not installed", str(ctx.exception))

    def test_svn_backend_uses_contextual_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / ".svn").mkdir()
            backend = SvnBackend(Path(td))
            err = subprocess.CalledProcessError(1, ["svn", "info"], stderr="E195000")
            with (
                patch("iacorrect.vcs.subprocess.run", side_effect=err),
                self.assertRaises(VcsError) as ctx,
            ):
                backend.head_revision()
            self.assertIn("svn --non-interactive info", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
