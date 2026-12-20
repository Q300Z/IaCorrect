"""Unit tests for GitBackend and production-hardened SvnBackend."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from iacorrect.vcs import GitBackend, NoVcsBackend, SvnBackend, detect_vcs


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class TestVcsBackends(unittest.TestCase):
    def test_git_backend_utf8_diff_uncommitted_and_cochanges(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Tester")

            (repo / "A.java").write_text("class A {}", encoding="utf-8")
            (repo / "résumé.java").write_text("class Resume {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")
            rev1 = _git(repo, "rev-parse", "HEAD")

            (repo / "A.java").write_text("class A { int x; }", encoding="utf-8")
            (repo / "résumé.java").unlink()
            (repo / "B.java").write_text("class B {}", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "update")
            rev2 = _git(repo, "rev-parse", "HEAD")

            vcs = detect_vcs(repo)
            self.assertIsInstance(vcs, GitBackend)
            assert isinstance(vcs, GitBackend)
            self.assertTrue(vcs.is_ancestor(rev1, rev2))

            diff = vcs.diff_since(rev1, rev2)
            self.assertIn("A.java", diff.upsert_paths)
            self.assertIn("B.java", diff.upsert_paths)
            self.assertIn("résumé.java", diff.deleted_paths)

            co = vcs.cochange_commits(None, rev2, max_files=15)
            self.assertGreaterEqual(len(co), 2)

            # Working tree uncommitted changes
            (repo / "untracked.java").write_text("class U {}", encoding="utf-8")
            wt = vcs.uncommitted_changes()
            self.assertIn("untracked.java", wt.upsert_paths)

    def test_git_commit_log_messages_files_and_merge_exclusion(self) -> None:
        """commit_log retourne (hash, message, date, fichiers) hors merges."""
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Tester")

            (repo / "A.java").write_text("class A {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "initial scaffold")

            _git(repo, "checkout", "-b", "feature")
            (repo / "C.java").write_text("class C {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add C on feature")
            _git(repo, "checkout", "-")
            (repo / "B.java").write_text("class B {}", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add B")
            _git(repo, "merge", "--no-ff", "feature", "-m", "merge feature branch")
            head = _git(repo, "rev-parse", "HEAD")
            merge_hash = head

            vcs = detect_vcs(repo)
            assert isinstance(vcs, GitBackend)
            records = vcs.commit_log(None, head)

            hashes = {r.hash for r in records}
            self.assertNotIn(merge_hash, hashes)  # --no-merges
            self.assertEqual(len(records), 3)

            by_msg = {r.message: r for r in records}
            self.assertEqual(set(by_msg), {"initial scaffold", "add C on feature", "add B"})
            self.assertEqual(by_msg["add B"].files, ("B.java",))
            self.assertEqual(by_msg["initial scaffold"].files, ("A.java",))
            self.assertIn("T", by_msg["add B"].committed_at)  # date ISO-8601

            # Borne basse : depuis 'add B', le walk remonte 'add C on feature'
            # (atteignable depuis HEAD via le merge) mais jamais 'add B' lui-même.
            since = by_msg["add B"].hash
            after = vcs.commit_log(since, head)
            self.assertEqual({r.message for r in after}, {"add C on feature"})

    def test_no_vcs_commit_log_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vcs = NoVcsBackend(Path(td))
            self.assertEqual(vcs.commit_log(None, "no-vcs"), [])

    def test_svn_backend_mocked_streaming_branches_and_subcheckout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".svn").mkdir()
            sub = root / "module-a"
            sub.mkdir()

            vcs = detect_vcs(sub)
            self.assertIsInstance(vcs, SvnBackend)
            assert isinstance(vcs, SvnBackend)
            self.assertTrue(vcs.is_rollback("120", "115"))
            self.assertFalse(vcs.is_rollback("115", "120"))

            def fake_run(cmd, **kwargs):
                res = MagicMock()
                if "relative-url" in cmd:
                    res.stdout = "^/app/branches/v2\n"
                elif "revision" in cmd:
                    res.stdout = "150\n"
                elif "--summarize" in cmd:
                    res.stdout = (
                        "M       src/Foo.java\nD       src/legacy_dir\nA       src/Bar.java\n"
                    )
                elif "status" in cmd:
                    res.stdout = (
                        "!       src/Missing.java\n"
                        "C       src/Conflict.java\n"
                        "?       src/New.java\n"
                    )
                else:
                    res.stdout = ""
                self.assertIn("--non-interactive", cmd)
                return res

            xml_log = (
                b'<?xml version="1.0"?>'
                b"<log>"
                b'<logentry revision="149"><paths>'
                b'<path kind="file">/app/branches/v2/src/Foo.java</path>'
                b'<path kind="file">/app/branches/v2/src/Bar.java</path>'
                b'<path kind="dir">/app/branches/v2/src</path>'
                b"</paths></logentry>"
                b"</log>"
            )

            class FakeProc:
                def __init__(self, *args, **kwargs):
                    self.stdout = io.BytesIO(xml_log)
                    self.stderr = io.BytesIO(b"")
                    self.returncode = 0

                def wait(self):
                    return 0

            with (
                patch("iacorrect.vcs.subprocess.run", side_effect=fake_run),
                patch("iacorrect.vcs.subprocess.Popen", side_effect=FakeProc) as mock_popen,
            ):
                diff = vcs.diff_since("140", "150")
                self.assertEqual(diff.upsert_paths, ["src/Bar.java", "src/Foo.java"])
                self.assertEqual(diff.deleted_dirs, ["src/legacy_dir"])

                wt = vcs.uncommitted_changes()
                self.assertEqual(wt.deleted_paths, ["src/Missing.java"])
                self.assertEqual(wt.upsert_paths, ["src/Conflict.java", "src/New.java"])

                commits = vcs.cochange_commits("140", "150", max_files=15)
                self.assertEqual(commits, [["src/Bar.java", "src/Foo.java"]])
                popen_cmd = mock_popen.call_args[0][0]
                self.assertIn("--non-interactive", popen_cmd)
                self.assertIn("--limit", popen_cmd)

    def test_no_vcs_fallback_and_empty_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plain = Path(td) / "plain_project"
            plain.mkdir()
            vcs = detect_vcs(plain)
            self.assertIsInstance(vcs, NoVcsBackend)
            self.assertEqual(vcs.head_revision(), "no-vcs")

            empty_git = Path(td) / "empty_git"
            empty_git.mkdir()
            _git(empty_git, "init")
            vcs_empty = detect_vcs(empty_git)
            self.assertIsInstance(vcs_empty, NoVcsBackend)

            with self.assertRaises(FileNotFoundError):
                detect_vcs(Path(td) / "does_not_exist")


if __name__ == "__main__":
    unittest.main()
