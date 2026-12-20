"""Unit tests for the unindexed exploration agent (agent_unindexed)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from iacorrect.agent_unindexed import TOOLS, _exec_tool, explore_unindexed
from iacorrect.config import Settings

_USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _tool_call(name: str, args: dict | str, call_id: str | None = "c1") -> dict:
    fn: dict = {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}
    tc: dict = {"function": fn}
    if call_id is not None:
        tc["id"] = call_id
    return {"role": "assistant", "content": "", "tool_calls": [tc]}


class _FakeLLM:
    """Scripted stand-in for LLMClient.chat_raw."""

    def __init__(self, responses: list[tuple[dict, dict | None]]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[list[dict], list[dict] | None]] = []
        self.closed = False

    def chat_raw(self, messages, tools=None, max_tokens=0, temperature=0.0, disable_thinking=False):
        self.calls.append((messages, tools))
        return self._responses.pop(0)

    def close(self) -> None:
        self.closed = True


class _RepoTestCase(unittest.TestCase):
    """Repo fixture: tracked Java files, an excluded build/ dir, one untracked file."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name).resolve()
        self.root = root
        repo = root / "repo"
        repo.mkdir()
        (repo / "Main.java").write_text(
            "public class Main {\n    String token;\n}\n", encoding="utf-8"
        )
        (repo / "src").mkdir()
        (repo / "src" / "Service.java").write_text(
            "class Service {\n    String TOKEN = null;\n}\n", encoding="utf-8"
        )
        (repo / "build").mkdir()
        (repo / "build" / "Out.java").write_text("class Out { String token; }\n", encoding="utf-8")
        (repo / "weird.txt").write_text("value = a[b\n", encoding="utf-8")
        _git(repo, "init", "-q")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        # Untracked on purpose: git grep must not see it.
        (repo / "untracked.txt").write_text("UNIQ_UNTRACKED marker\n", encoding="utf-8")
        self.repo = repo
        self.settings = Settings(
            project_root=root,
            repo_dir=repo,
            db_path=root / "index.db",
            cache_dir=root / ".cache",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def exec_tool(self, name: str, args: dict) -> str:
        return _exec_tool(self.repo, name, args, excluded_dirs=self.settings.excluded_dirs)


class TestToolsSchema(unittest.TestCase):
    def test_tools_declare_expected_names(self) -> None:
        names = {t["function"]["name"] for t in TOOLS}
        self.assertEqual(names, {"list_dir", "glob_files", "grep", "read_file"})
        for tool in TOOLS:
            self.assertEqual(tool["type"], "function")
            self.assertIn("parameters", tool["function"])


class TestExecToolListDir(_RepoTestCase):
    def test_lists_dirs_first_sorted(self) -> None:
        out = self.exec_tool("list_dir", {})
        self.assertEqual(out.splitlines(), ["src/", "Main.java", "untracked.txt", "weird.txt"])

    def test_excludes_default_dirs(self) -> None:
        out = self.exec_tool("list_dir", {"path": "."})
        self.assertNotIn("build", out)
        self.assertNotIn(".git", out)

    def test_empty_directory(self) -> None:
        (self.repo / "emptydir").mkdir()
        self.assertEqual(self.exec_tool("list_dir", {"path": "emptydir"}), "(empty directory)")

    def test_missing_directory(self) -> None:
        self.assertEqual(
            self.exec_tool("list_dir", {"path": "nope"}), "Error: directory not found: nope"
        )

    def test_traversal_rejected(self) -> None:
        self.assertEqual(
            self.exec_tool("list_dir", {"path": "../outside"}),
            "Error: directory not found: ../outside",
        )

    def test_truncated_at_80_entries(self) -> None:
        many = self.repo / "many"
        many.mkdir()
        for i in range(85):
            (many / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
        lines = self.exec_tool("list_dir", {"path": "many"}).splitlines()
        self.assertEqual(len(lines), 81)
        self.assertEqual(lines[-1], "... (truncated at 80 entries)")


class TestExecToolGlob(_RepoTestCase):
    def test_pattern_required(self) -> None:
        self.assertEqual(self.exec_tool("glob_files", {}), "Error: pattern is required")

    def test_root_pattern_not_recursive(self) -> None:
        self.assertEqual(self.exec_tool("glob_files", {"pattern": "*.java"}), "Main.java")

    def test_subdir_pattern(self) -> None:
        self.assertEqual(
            self.exec_tool("glob_files", {"pattern": "src/*.java"}), "src/Service.java"
        )

    def test_recursive_pattern(self) -> None:
        out = self.exec_tool("glob_files", {"pattern": "**/*.java"}).splitlines()
        self.assertEqual(out, ["Main.java", "src/Service.java"])

    def test_excluded_dirs_filtered(self) -> None:
        # build/Out.java exists but build/ is excluded by default.
        out = self.exec_tool("glob_files", {"pattern": "**/*.java"}).splitlines()
        self.assertNotIn("build/Out.java", out)

    def test_no_match(self) -> None:
        self.assertEqual(
            self.exec_tool("glob_files", {"pattern": "nope/*.xyz"}), "No files matched."
        )

    def test_truncated_at_50_matches(self) -> None:
        many = self.repo / "many"
        many.mkdir()
        for i in range(55):
            (many / f"f{i:03d}.txt").write_text("x", encoding="utf-8")
        lines = self.exec_tool("glob_files", {"pattern": "many/*.txt"}).splitlines()
        self.assertEqual(len(lines), 51)
        self.assertEqual(lines[-1], "... (truncated at 50 matches)")


class TestExecToolGrep(_RepoTestCase):
    def test_pattern_required(self) -> None:
        self.assertEqual(self.exec_tool("grep", {"pattern": ""}), "Error: pattern is required")

    def test_case_insensitive_match(self) -> None:
        out = self.exec_tool("grep", {"pattern": "TOKEN"})
        self.assertIn("Main.java:2:", out)
        self.assertIn("src/Service.java:2:", out)

    def test_no_match(self) -> None:
        self.assertEqual(self.exec_tool("grep", {"pattern": "zzznope"}), "No matches found.")

    def test_path_not_found(self) -> None:
        self.assertEqual(
            self.exec_tool("grep", {"pattern": "token", "path": "nope"}),
            "Error: path not found: nope",
        )

    def test_untracked_file_not_searched(self) -> None:
        self.assertEqual(
            self.exec_tool("grep", {"pattern": "UNIQ_UNTRACKED"}), "No matches found."
        )

    def test_invalid_regex_falls_back_to_fixed_string(self) -> None:
        # "[" is an invalid ERE; git grep exits 128, the tool must retry with -F.
        out = self.exec_tool("grep", {"pattern": "a[b"})
        self.assertIn("weird.txt:1:", out)

    def test_truncated_at_40_matches(self) -> None:
        (self.repo / "many.txt").write_text(
            "\n".join(f"needle line {i}" for i in range(45)) + "\n", encoding="utf-8"
        )
        _git(self.repo, "add", "many.txt")
        _git(self.repo, "commit", "-qm", "many")
        lines = self.exec_tool("grep", {"pattern": "needle"}).splitlines()
        self.assertEqual(len(lines), 41)
        self.assertEqual(lines[-1], "... (5 more matches truncated)")


class TestExecToolReadFile(_RepoTestCase):
    def test_reads_numbered_lines(self) -> None:
        out = self.exec_tool("read_file", {"path": "Main.java"})
        self.assertTrue(out.startswith("1: public class Main {"))
        self.assertIn("2:     String token;", out)

    def test_explicit_slice(self) -> None:
        out = self.exec_tool("read_file", {"path": "Main.java", "start_line": 3, "end_line": 3})
        self.assertEqual(out, "3: }")

    def test_invalid_path_denied(self) -> None:
        out = self.exec_tool("read_file", {"path": "../outside"})
        self.assertIn("<access denied", out)

    def test_unknown_tool(self) -> None:
        self.assertEqual(_exec_tool(self.repo, "hack", {}), "Error: unknown tool 'hack'")


class TestExploreUnindexed(_RepoTestCase):
    def _explore(self, responses: list[tuple[dict, dict | None]], **kwargs) -> tuple[dict, _FakeLLM]:
        fake = _FakeLLM(responses)
        with patch("iacorrect.agent_unindexed.LLMClient", return_value=fake):
            result = explore_unindexed("Where is the token used?", self.settings, **kwargs)
        return result, fake

    def test_two_turns_tool_then_final(self) -> None:
        final = {"role": "assistant", "content": "## Cause racine\n`Main.java:2`", "tool_calls": []}
        result, fake = self._explore(
            [(_tool_call("list_dir", {}), _USAGE), (final, _USAGE)],
            max_turns=2,
        )
        self.assertEqual(result["diagnosis"], "## Cause racine\n`Main.java:2`")
        self.assertEqual(len(result["tool_trace"]), 1)
        self.assertEqual(result["tool_trace"][0]["tool"], "list_dir")
        self.assertEqual(result["metrics"]["llm_calls"], 2)
        self.assertEqual(result["metrics"]["tool_calls"], 1)
        # Last turn must not advertise tools.
        self.assertIsNone(fake.calls[1][1])
        self.assertTrue(fake.closed)

    def test_last_turn_forced_without_tools_after_limit(self) -> None:
        final = {"role": "assistant", "content": "done", "tool_calls": None}
        _, fake = self._explore(
            [(_tool_call("list_dir", {}), _USAGE), (final, _USAGE)],
            max_turns=2,
        )
        last_messages = fake.calls[1][0]
        self.assertIn("Limite d'appels d'outils atteinte", last_messages[-1]["content"])

    def test_files_read_tracked_without_duplicates(self) -> None:
        final = {"role": "assistant", "content": "ok", "tool_calls": []}
        result, _ = self._explore(
            [
                (_tool_call("read_file", {"path": "Main.java"}, call_id="c1"), _USAGE),
                (_tool_call("read_file", {"path": "Main.java"}, call_id="c2"), _USAGE),
                (final, _USAGE),
            ],
            max_turns=3,
        )
        self.assertEqual(result["files_read"], ["Main.java"])

    def test_invalid_json_arguments_recorded(self) -> None:
        final = {"role": "assistant", "content": "ok", "tool_calls": []}
        result, fake = self._explore(
            [
                (_tool_call("list_dir", "{not json", call_id=None), _USAGE),
                (final, _USAGE),
            ],
            max_turns=2,
        )
        self.assertEqual(len(result["tool_trace"]), 1)
        tool_msg = [m for m in fake.calls[1][0] if m.get("role") == "tool"][-1]
        self.assertTrue(tool_msg["content"].startswith("Error parsing JSON arguments:"))
        # Missing tool_call id falls back to a generated one.
        self.assertEqual(tool_msg["tool_call_id"], "call_1")

    def test_tool_execution_exception_caught(self) -> None:
        # start_line="abc" makes int() raise inside _exec_tool.
        final = {"role": "assistant", "content": "ok", "tool_calls": []}
        _, fake = self._explore(
            [
                (
                    _tool_call("read_file", {"path": "Main.java", "start_line": "abc"}),
                    _USAGE,
                ),
                (final, _USAGE),
            ],
            max_turns=2,
        )
        tool_msg = [m for m in fake.calls[1][0] if m.get("role") == "tool"][-1]
        self.assertTrue(tool_msg["content"].startswith("Error executing tool 'read_file'"))

    def test_max_turns_one_calls_llm_without_tools(self) -> None:
        final = {"role": "assistant", "content": "instant answer", "tool_calls": []}
        result, fake = self._explore([(final, _USAGE)], max_turns=1)
        self.assertEqual(result["diagnosis"], "instant answer")
        self.assertEqual(result["tool_trace"], [])
        self.assertEqual(len(fake.calls), 1)
        self.assertIsNone(fake.calls[0][1])

    def test_usage_accumulated(self) -> None:
        final = {"role": "assistant", "content": "ok", "tool_calls": []}
        result, _ = self._explore(
            [(_tool_call("list_dir", {}), _USAGE), (final, _USAGE)],
            max_turns=2,
        )
        metrics = result["metrics"]
        self.assertEqual(metrics["prompt_tokens"], 20)
        self.assertEqual(metrics["completion_tokens"], 10)
        self.assertEqual(metrics["total_tokens"], 30)


if __name__ == "__main__":
    unittest.main()