"""E2E tests for linked & independent multi-project workspaces (iacorrect.toml + depends_on)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from iacorrect.analyzer import analyze_issue
from iacorrect.config import WorkspaceConfig
from iacorrect.indexer import index_repository
from iacorrect.retriever import RetrievalHit
from iacorrect.workspace import WorkspaceRetriever


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class _FakeEmbedder:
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


class _CrossProjectLLM:
    def __init__(self) -> None:
        self._turn = 0

    def chat(self, *args, **kwargs) -> str:
        return "Summary"

    def chat_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        disable_thinking: bool = True,
        usage=None,
    ) -> dict:
        if usage is not None:
            usage.add({"prompt_tokens": 150, "completion_tokens": 50, "total_tokens": 200})
        return {
            "kind": "bug",
            "problem": "Validation échoue dans CheckoutService lors de l'appel à BaseValidator.",
            "intent": "Vérifier l'implémentation de BaseValidator dans common-lib.",
            "exact_terms": ["CheckoutService", "BaseValidator", "validateOrder"],
            "keywords": ["checkout", "validator", "order"],
            "semantic_query": "Validate order in CheckoutService using BaseValidator",
            "likely_paths": ["src/main/java/com/app"],
        }

    def chat_raw(self, messages: list[dict], tools=None, **kwargs) -> tuple[dict, dict]:
        usage = {"prompt_tokens": 250, "completion_tokens": 40, "total_tokens": 290}
        if tools is not None and self._turn == 0:
            self._turn += 1
            return (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "find_implementations",
                                "arguments": json.dumps({"type_name": "BaseValidator"}),
                            },
                        },
                        {
                            "id": "c2",
                            "type": "function",
                            "function": {
                                "name": "read_symbol",
                                "arguments": json.dumps(
                                    {
                                        "file_path": "src/main/java/com/common/DefaultValidator.java",
                                        "symbol_name": "isValid",
                                        "project": "common-lib",
                                    }
                                ),
                            },
                        },
                    ],
                },
                usage,
            )
        return (
            {
                "role": "assistant",
                "content": (
                    "## 1. Cause racine\n"
                    "`app-web` (`CheckoutService.java`) délègue à `DefaultValidator.isValid()` dans `common-lib`.\n"
                ),
            },
            usage,
        )


class TestMultiProjectWorkspace(unittest.TestCase):
    def test_linked_projects_search_graph_and_analyze(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            common_repo = root / "repos/common-lib"
            app_repo = root / "repos/app-web"
            (common_repo / "src/main/java/com/common").mkdir(parents=True)
            (app_repo / "src/main/java/com/app").mkdir(parents=True)

            (common_repo / "src/main/java/com/common/BaseValidator.java").write_text(
                "package com.common;\npublic interface BaseValidator { boolean isValid(String val); }\n",
                encoding="utf-8",
            )
            (common_repo / "src/main/java/com/common/DefaultValidator.java").write_text(
                "package com.common;\npublic class DefaultValidator implements BaseValidator {\n  public boolean isValid(String val) { return val != null && !val.isEmpty(); }\n}\n",
                encoding="utf-8",
            )
            _git(common_repo, "init")
            _git(common_repo, "config", "user.email", "t@e.com")
            _git(common_repo, "config", "user.name", "T")
            _git(common_repo, "add", ".")
            _git(common_repo, "commit", "-m", "init common-lib")

            (app_repo / "src/main/java/com/app/CheckoutService.java").write_text(
                "package com.app;\nimport com.common.BaseValidator;\npublic class CheckoutService {\n  private BaseValidator validator;\n  public boolean validateOrder(String code) { return validator.isValid(code); }\n}\n",
                encoding="utf-8",
            )
            _git(app_repo, "init")
            _git(app_repo, "config", "user.email", "t@e.com")
            _git(app_repo, "config", "user.name", "T")
            _git(app_repo, "add", ".")
            _git(app_repo, "commit", "-m", "init app-web")

            toml_path = root / "iacorrect.toml"
            toml_path.write_text(
                """
[storage]
data_dir = "./data"

[projects.common-lib]
path = "./repos/common-lib"
vcs = "git"
description = "Shared validators"

[projects.app-web]
path = "./repos/app-web"
vcs = "git"
depends_on = ["common-lib"]
description = "Web checkout app"
""",
                encoding="utf-8",
            )

            ws = WorkspaceConfig.from_toml(toml_path)
            chain = ws.resolve_project_chain("app-web")
            self.assertEqual([p.name for p in chain], ["app-web", "common-lib"])

            embedder = _FakeEmbedder()
            index_repository(ws.settings_for_project("common-lib"), full=True, embedder=embedder)
            index_repository(ws.settings_for_project("app-web"), full=True, embedder=embedder)

            with WorkspaceRetriever(ws, "app-web", embedder) as wr:
                impls = wr.find_implementations("BaseValidator")
                self.assertEqual(len(impls), 1)
                self.assertEqual(impls[0]["project"], "common-lib")
                self.assertEqual(impls[0]["source_class"], "DefaultValidator")

                hits = wr.search_symbols("CheckoutService BaseValidator", "validate order", top_k=6)
                projects_hit = {h.project for h in hits}
                self.assertIn("app-web", projects_hit)
                self.assertIn("common-lib", projects_hit)

                # Plumbing guard: search_scope is accepted and forwarded per
                # project (the analyzer wires Pass-1 likely_paths through it).
                # The primary target is still found; common-lib falls back to
                # global since its files sit outside the scope prefix.
                scoped = wr.search_symbols(
                    "CheckoutService BaseValidator",
                    "validate order",
                    top_k=6,
                    search_scope=["src/main/java/com/app"],
                )
                self.assertTrue(
                    any(
                        "CheckoutService" in (h.symbol_name or "")
                        or "CheckoutService" in h.file_path
                        for h in scoped
                    )
                )
                for h in scoped:
                    if h.project == "app-web":
                        self.assertTrue(h.file_path.startswith("src/main/java/com/app/"))

            res = analyze_issue(
                "La validation échoue dans CheckoutService.",
                ws.settings_for_project("app-web"),
                workspace=ws,
                project_name="app-web",
                embedder=embedder,
                llm=_CrossProjectLLM(),
            )
            self.assertEqual(res["metrics"]["tool_calls"], 2)
            self.assertIn("DefaultValidator.isValid()", res["diagnosis"])

    def test_cycle_detection_in_workspace_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            toml_path = root / "iacorrect.toml"
            toml_path.write_text(
                """
[projects.a]
path = "./a"
depends_on = ["b"]

[projects.b]
path = "./b"
depends_on = ["a"]
""",
                encoding="utf-8",
            )
            ws = WorkspaceConfig.from_toml(toml_path)
            with self.assertRaises(ValueError):
                ws.resolve_project_chain("a")

    def test_workspace_annotate_staleness_flags_changed_files(self) -> None:
        """Lot E parity: workspace search must flag stale hits per project DB."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lib_repo = root / "repos/lib"
            app_repo = root / "repos/app"
            (lib_repo / "src").mkdir(parents=True)
            (app_repo / "src").mkdir(parents=True)
            lib_file = lib_repo / "src/Validator.java"
            app_file = app_repo / "src/Checkout.java"
            lib_file.write_text(
                "package lib;\npublic class Validator { public boolean isValid(String v) { return true; } }\n",
                encoding="utf-8",
            )
            app_file.write_text(
                "package app;\npublic class Checkout { public void run() { Validator.isValid(\"x\"); } }\n",
                encoding="utf-8",
            )
            for repo in (lib_repo, app_repo):
                _git(repo, "init")
                _git(repo, "config", "user.email", "t@e.com")
                _git(repo, "config", "user.name", "T")
                _git(repo, "add", ".")
                _git(repo, "commit", "-m", "init")

            toml_path = root / "iacorrect.toml"
            toml_path.write_text(
                """
[storage]
data_dir = "./data"

[projects.lib]
path = "./repos/lib"
vcs = "git"

[projects.app]
path = "./repos/app"
vcs = "git"
depends_on = ["lib"]
""",
                encoding="utf-8",
            )
            ws = WorkspaceConfig.from_toml(toml_path)
            embedder = _FakeEmbedder()
            index_repository(ws.settings_for_project("lib"), full=True, embedder=embedder)
            index_repository(ws.settings_for_project("app"), full=True, embedder=embedder)

            with WorkspaceRetriever(ws, "app", embedder) as wr:
                hits = wr.search_files("Validator Checkout", "validate checkout", top_k=20)
                self.assertTrue(hits)
                # Both project DBs are queried: the annotation must group by
                # project, not assume a single DB.
                self.assertEqual({h.project for h in hits}, {"app", "lib"})
                self.assertTrue(all(not h.stale for h in hits))

                # Both files change on disk after indexing.
                lib_file.write_text(
                    "package lib;\npublic class Validator { public boolean isValid(String v) { return false; } }\n",
                    encoding="utf-8",
                )
                app_file.write_text(
                    "package app;\npublic class Checkout { public void run() { Validator.isValid(\"y\"); } }\n",
                    encoding="utf-8",
                )

                stale_count = wr.annotate_staleness(hits)
                self.assertEqual(stale_count, len(hits))
                self.assertTrue(all(h.stale for h in hits))

                # A hit whose project is unknown cannot be verified: stale.
                ghost = RetrievalHit(
                    file_path="ghost/Missing.java", score=0.5, sources=["fts"], project="ghost"
                )
                self.assertEqual(wr.annotate_staleness([ghost]), 1)
                self.assertTrue(ghost.stale)


if __name__ == "__main__":
    unittest.main()
