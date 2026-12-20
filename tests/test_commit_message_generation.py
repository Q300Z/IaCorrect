"""Tests for opt-in LLM drafting of empty commit messages (schema v6).

``index --generate-commit-messages`` drafts a subject line for commits whose
VCS message is empty, grounded only on indexed file context (summary or class
skeleton — never the raw diff). Drafts are stored with ``source = 'llm'`` so
human and synthetic intent stay distinguishable, and the leave-one-out
benchmark (mined from git, with ``exclude_commit``) never sees them as
ground truth.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.indexer import _sanitize_commit_message, index_repository


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class _FakeEmbedder:
    """Deterministic 16-dim embedder (no ONNX needed for these tests)."""

    dim = 16

    def _vec(self, text: str) -> list[float]:
        digest = hashlib.sha256(text.encode("utf-8", errors="replace")).digest()
        vals = [(digest[i] / 127.5) - 1.0 for i in range(16)]
        norm = sum(v * v for v in vals) ** 0.5 or 1.0
        return [v / norm for v in vals]

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


class _DraftLLM:
    """Records prompts and replies with queued (or default) draft messages."""

    def __init__(self, replies: list[str] | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self._replies = list(replies) if replies else []

    def chat(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = False,
        usage=None,
    ) -> str:
        self.calls.append((system, user))
        if self._replies:
            return self._replies.pop(0)
        return "fix: handle empty input in TokenService"

    def chat_json(self, *args, **kwargs) -> str:  # pragma: no cover - unused here
        raise AssertionError("chat_json must not be called for commit-message drafting")

    def chat_raw(self, *args, **kwargs):  # pragma: no cover - unused here
        raise AssertionError("chat_raw must not be called for commit-message drafting")


def _make_repo(root: Path) -> Path:
    """Git repo with one Java file and one normal (human-message) commit."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "gen@example.com")
    _git(repo, "config", "user.name", "Gen")
    src = repo / "src" / "main" / "java" / "com" / "demo"
    src.mkdir(parents=True)
    (src / "TokenService.java").write_text(
        "package com.demo;\n"
        "public class TokenService {\n"
        "    public String refresh(String token) { return token; }\n"
        "}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "feat: initial token service")
    return repo


def _touch_java(repo: Path, marker: str) -> None:
    path = repo / "src" / "main" / "java" / "com" / "demo" / "TokenService.java"
    path.write_text(
        f"package com.demo;\n"
        f"public class TokenService {{\n"
        f"    // {marker}\n"
        f"    public String refresh(String token) {{ return token; }}\n"
        f"}}\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")


def _settings(root: Path, repo: Path) -> Settings:
    return Settings(
        project_root=root,
        repo_dir=repo,
        db_path=root / "data" / "gen.db",
        cache_dir=root / ".cache",
        embedding_model="fake-embedder",
        embedding_dim=16,
    )


class TestGenerateCommitMessages(unittest.TestCase):
    def test_empty_message_commit_gets_llm_draft(self) -> None:
        """The flag drafts empty-message commits from indexed context, source='llm'."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            _touch_java(repo, "v2")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            empty_hash = _git(repo, "rev-parse", "HEAD")
            first_hash = _git(repo, "rev-parse", "HEAD~1")

            settings = _settings(root, repo)
            llm = _DraftLLM()
            res = index_repository(
                settings,
                generate_commit_messages=True,
                embedder=_FakeEmbedder(),
                llm=llm,
            )

            self.assertEqual(res["commit_messages_generated"], 1)
            self.assertEqual(len(llm.calls), 1)
            # La matière fournée au LLM vient du contexte indexé (squelette),
            # jamais du diff brut.
            self.assertIn("TokenService.java", llm.calls[0][1])
            self.assertNotIn("diff --git", llm.calls[0][1])

            conn = connect(settings.db_path)
            row = conn.execute(
                "SELECT message, source FROM commits WHERE hash = ?", (empty_hash,)
            ).fetchone()
            self.assertEqual(row[0], "fix: handle empty input in TokenService")
            self.assertEqual(row[1], "llm")
            row = conn.execute(
                "SELECT message, source FROM commits WHERE hash = ?", (first_hash,)
            ).fetchone()
            self.assertEqual((row[0], row[1]), ("feat: initial token service", "vcs"))
            n_vecs = conn.execute(
                "SELECT COUNT(*) FROM vec_item_map WHERE item_type = 'commit'"
            ).fetchone()[0]
            self.assertEqual(n_vecs, 2)
            conn.close()

    def test_default_run_skips_then_flag_retries(self) -> None:
        """Without the flag nothing is drafted; a later flagged run retries (same HEAD)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            _touch_java(repo, "v2")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            empty_hash = _git(repo, "rev-parse", "HEAD")

            settings = _settings(root, repo)
            res = index_repository(settings, embedder=_FakeEmbedder())
            self.assertEqual(res["commit_messages_generated"], 0)
            conn = connect(settings.db_path)
            n = conn.execute(
                "SELECT COUNT(*) FROM commits WHERE hash = ?", (empty_hash,)
            ).fetchone()[0]
            self.assertEqual(n, 0)
            conn.close()

            # Second run, HEAD unchanged: the full-walk path must still retry.
            llm = _DraftLLM()
            res = index_repository(
                settings,
                generate_commit_messages=True,
                embedder=_FakeEmbedder(),
                llm=llm,
            )
            self.assertEqual(res["commit_messages_generated"], 1)
            self.assertEqual(len(llm.calls), 1)
            conn = connect(settings.db_path)
            row = conn.execute(
                "SELECT source FROM commits WHERE hash = ?", (empty_hash,)
            ).fetchone()
            self.assertEqual(row[0], "llm")
            conn.close()

    def test_commit_without_indexed_material_is_skipped(self) -> None:
        """No fabrication: a commit whose files have no indexed context is skipped.

        Un fichier binaire (``.bin``) n'a pas d'extracteur : il n'entre jamais
        dans la table ``files``, le commit n'a donc aucune matière indexée.
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            (repo / "data.bin").write_bytes(b"\x00\x01\x02")
            _git(repo, "add", "-A")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            orphan_hash = _git(repo, "rev-parse", "HEAD")

            settings = _settings(root, repo)
            llm = _DraftLLM()
            res = index_repository(
                settings,
                generate_commit_messages=True,
                embedder=_FakeEmbedder(),
                llm=llm,
            )
            self.assertEqual(res["commit_messages_generated"], 0)
            self.assertEqual(llm.calls, [])
            conn = connect(settings.db_path)
            n = conn.execute(
                "SELECT COUNT(*) FROM commits WHERE hash = ?", (orphan_hash,)
            ).fetchone()[0]
            self.assertEqual(n, 0)
            conn.close()

    def test_max_generated_commits_caps_drafts(self) -> None:
        """max_generated_commit_messages bounds how many empty commits are drafted."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            _touch_java(repo, "v2")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            first_empty = _git(repo, "rev-parse", "HEAD")
            _touch_java(repo, "v3")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            second_empty = _git(repo, "rev-parse", "HEAD")

            settings = _settings(root, repo)
            llm = _DraftLLM()
            res = index_repository(
                settings,
                generate_commit_messages=True,
                max_generated_commit_messages=1,
                embedder=_FakeEmbedder(),
                llm=llm,
            )
            self.assertEqual(res["commit_messages_generated"], 1)
            self.assertEqual(len(llm.calls), 1)
            conn = connect(settings.db_path)
            n = conn.execute(
                "SELECT COUNT(*) FROM commits WHERE source = 'llm'"
            ).fetchone()[0]
            self.assertEqual(n, 1)
            # Exactly one of the two empty commits was drafted.
            drafted = {
                r[0]
                for r in conn.execute("SELECT hash FROM commits WHERE source = 'llm'")
            }
            self.assertEqual(len(drafted), 1)
            self.assertTrue(drafted <= {first_empty, second_empty})
            conn.close()

    def test_second_run_does_not_regenerate(self) -> None:
        """Drafted commits are never regenerated (known-set skip, append-only)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _make_repo(root)
            _touch_java(repo, "v2")
            _git(repo, "commit", "--allow-empty-message", "-m", "")
            empty_hash = _git(repo, "rev-parse", "HEAD")

            settings = _settings(root, repo)
            llm = _DraftLLM()
            index_repository(
                settings,
                generate_commit_messages=True,
                embedder=_FakeEmbedder(),
                llm=llm,
            )
            self.assertEqual(len(llm.calls), 1)

            res = index_repository(
                settings,
                generate_commit_messages=True,
                embedder=_FakeEmbedder(),
                llm=llm,
            )
            self.assertEqual(res["commit_messages_generated"], 0)
            self.assertEqual(len(llm.calls), 1)  # pas de second appel LLM
            conn = connect(settings.db_path)
            row = conn.execute(
                "SELECT message FROM commits WHERE hash = ?", (empty_hash,)
            ).fetchone()
            self.assertEqual(row[0], "fix: handle empty input in TokenService")
            conn.close()


class TestSanitizeCommitMessage(unittest.TestCase):
    def test_strips_quotes_periods_and_collapses_whitespace(self) -> None:
        self.assertEqual(
            _sanitize_commit_message('"feat: add refresh endpoint."\n'),
            "feat: add refresh endpoint",
        )
        self.assertEqual(
            _sanitize_commit_message("  fix :  a   b  "),
            "fix : a b",
        )

    def test_rejects_empty_long_and_mechanical(self) -> None:
        self.assertEqual(_sanitize_commit_message(""), "")
        self.assertEqual(_sanitize_commit_message("   "), "")
        self.assertEqual(_sanitize_commit_message("x" * 161), "")
        self.assertEqual(_sanitize_commit_message("Bump version 2.0"), "")
        self.assertEqual(_sanitize_commit_message("[maven-release-plugin] prepare release"), "")


if __name__ == "__main__":
    unittest.main()