"""End-to-end regression tests for indexing, incremental updates, analyze_issue, and benchmark."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from iacorrect.analyzer import analyze_issue
from iacorrect.benchmark import run_benchmark
from iacorrect.config import Settings
from iacorrect.db import connect
from iacorrect.embeddings import pack_vector
from iacorrect.extractors import expected_version_for
from iacorrect.indexer import index_repository


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "core.quotePath=false", "-c", "commit.gpgsign=false", "-c", "user.name=IaCorrect Tests", "-c", "user.email=tests@iacorrect.invalid", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


class _DeterministicEmbedder:
    """Fast 16-dim deterministic embedder for E2E tests without ONNX download/CPU overhead."""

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
    """Drop-in replacement for iacorrect.embeddings.make_embedder in E2E tests."""
    return _DeterministicEmbedder(model_name, cache_dir)


class _ScriptedLLM:
    """Deterministic mock LLM exercising Pass 1 JSON, summaries, and Pass 2 bounded tools."""

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = 180.0,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        self.base_url = base_url
        self.model = model
        self._pass2_turn = 0

    def chat(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = False,
        usage=None,
    ) -> str:
        if usage is not None:
            usage.add({"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150})
        return "Service métier gérant les jetons et la validation des utilisateurs."

    def chat_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        disable_thinking: bool = True,
        usage=None,
    ) -> dict:
        if usage is not None:
            usage.add({"prompt_tokens": 200, "completion_tokens": 80, "total_tokens": 280})
        return {
            "kind": "bug",
            "problem": "Le refresh_token est perdu lors du rafraîchissement.",
            "intent": "Conserver l'ancien refresh_token.",
            "exact_terms": ["TokenService", "refreshToken", "TokenExtractor"],
            "keywords": ["refresh", "token", "preserve", "extract"],
            "semantic_query": "Preserve refresh token when server response omits it",
            "likely_paths": ["src/main/java/com/demo"],
        }

    def chat_raw(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = True,
    ) -> tuple[dict, dict]:
        usage = {"prompt_tokens": 300, "completion_tokens": 60, "total_tokens": 360}
        if tools is not None and self._pass2_turn == 0:
            self._pass2_turn += 1
            return (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "find_implementations",
                                "arguments": json.dumps({"type_name": "TokenExtractor"}),
                            },
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "read_symbol",
                                "arguments": json.dumps(
                                    {
                                        "file_path": "src/main/java/com/demo/JsonTokenExtractor.java",
                                        "symbol_name": "extract",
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
                    "`src/main/java/com/demo/TokenService.java:L10-L15` appelle `JsonTokenExtractor.extract()`.\n"
                    "## 2. Correctif\nConserver le champ `final` via une nouvelle instance.\n"
                ),
            },
            usage,
        )


def _create_sample_repo(repo: Path) -> None:
    (repo / "src/main/java/com/demo").mkdir(parents=True)
    (repo / "src/test/java/com/demo").mkdir(parents=True)
    (repo / "web").mkdir(parents=True)
    (repo / "conf").mkdir(parents=True)
    (repo / "db").mkdir(parents=True)

    (repo / "src/main/java/com/demo/TokenModel.java").write_text(
        """package com.demo;
public class TokenModel {
    private final String refreshToken;
    public TokenModel(String refreshToken) { this.refreshToken = refreshToken; }
    public String getRefreshToken() { return refreshToken; }
}
""",
        encoding="utf-8",
    )
    (repo / "src/main/java/com/demo/TokenExtractor.java").write_text(
        """package com.demo;
public interface TokenExtractor {
    TokenModel extract(String rawJson);
}
""",
        encoding="utf-8",
    )
    (repo / "src/main/java/com/demo/JsonTokenExtractor.java").write_text(
        """package com.demo;
public class JsonTokenExtractor implements TokenExtractor {
    @Override
    public TokenModel extract(String rawJson) {
        return new TokenModel(null);
    }
}
""",
        encoding="utf-8",
    )
    (repo / "src/main/java/com/demo/TokenService.java").write_text(
        """package com.demo;
public class TokenService {
    private final TokenExtractor extractor = new JsonTokenExtractor();
    public TokenModel refreshToken(String oldRefresh) {
        return extractor.extract("{}");
    }
    public void revokeToken(String token) {
        // revoke helper
    }
}
""",
        encoding="utf-8",
    )
    (repo / "src/test/java/com/demo/TokenServiceTest.java").write_text(
        """package com.demo;
public class TokenServiceTest {
    public void testRefreshTokenPreserved() {
        new TokenService().refreshToken("abc");
    }
}
""",
        encoding="utf-8",
    )
    (repo / "web/token.jsp").write_text(
        """<%@ page import="com.demo.TokenService" %>
<form action="/oauth/refresh"><input type="submit" value="Rafraichir le jeton" /></form>
""",
        encoding="utf-8",
    )
    (repo / "conf/spring.xml").write_text(
        '<beans><bean id="tokenSvc" class="com.demo.TokenService" /></beans>',
        encoding="utf-8",
    )
    (repo / "db/schema.sql").write_text(
        "CREATE TABLE oauth_tokens (id INT PRIMARY KEY, refresh_token VARCHAR(255));",
        encoding="utf-8",
    )
    (repo / "web/app.js").write_text(
        "function triggerRefresh() { return fetch('/oauth/refresh'); }",
        encoding="utf-8",
    )


class TestE2EPipeline(unittest.TestCase):
    def test_full_incremental_dirty_delete_analyze_and_benchmark(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init")
            _git(repo, "config", "user.email", "e2e@example.com")
            _git(repo, "config", "user.name", "E2E")

            _create_sample_repo(repo)
            (repo / ".gitignore").write_text("generated/\n*.gen.java\n", encoding="utf-8")
            (repo / "generated").mkdir(parents=True)
            (repo / "generated/IgnoredGen.java").write_text(
                "package gen; public class IgnoredGen {}", encoding="utf-8"
            )
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "feat: initial multi-language oauth token demo")

            # Add 2 historical modification commits for co_changes & benchmark
            (repo / "src/main/java/com/demo/TokenService.java").write_text(
                """package com.demo;
public class TokenService {
    private final TokenExtractor extractor = new JsonTokenExtractor();
    public TokenModel refreshToken(String oldRefresh) {
        if (oldRefresh == null) { throw new IllegalArgumentException("missing"); }
        return extractor.extract("{}");
    }
    public void revokeToken(String token) {
        // revoke helper v2
    }
}
""",
                encoding="utf-8",
            )
            (repo / "src/main/java/com/demo/JsonTokenExtractor.java").write_text(
                """package com.demo;
public class JsonTokenExtractor implements TokenExtractor {
    @Override
    public TokenModel extract(String rawJson) {
        if (rawJson == null) { return null; }
        return new TokenModel(null);
    }
}
""",
                encoding="utf-8",
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "fix: validate null refresh token input in TokenService")

            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=root / "data/test.db",
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )

            with (
                patch("iacorrect.indexer.make_embedder", _fake_make_embedder),
                patch("iacorrect.indexer.LLMClient", _ScriptedLLM),
                patch("iacorrect.analyzer.make_embedder", _fake_make_embedder),
                patch("iacorrect.analyzer.LLMClient", _ScriptedLLM),
                patch("iacorrect.benchmark.make_embedder", _fake_make_embedder),
            ):
                # 1. Full index + summaries
                res1 = index_repository(settings, full=True, summarize=True, max_summaries=10)
                self.assertEqual(res1["stats"]["files_total"], 9)
                self.assertGreater(res1["stats"]["type_relations"], 0)
                self.assertGreater(res1["stats"]["summary_vectors"], 0)
                # Commit-message intent space: history synced and embedded on full index.
                self.assertGreaterEqual(res1["commits_stored"], 1)
                self.assertGreaterEqual(res1["commit_vectors_embedded"], 1)
                self.assertGreaterEqual(res1["stats"]["commits"], 1)

                # 2. Incremental commit modifying 1 of 2 methods -> symbol reuse + summary invalidation
                (repo / "src/main/java/com/demo/TokenService.java").write_text(
                    """package com.demo;
public class TokenService {
    private final TokenExtractor extractor = new JsonTokenExtractor();
    public TokenModel refreshToken(String oldRefresh) {
        if (oldRefresh == null) { throw new IllegalArgumentException("missing"); }
        return extractor.extract("{}");
    }
    public void revokeToken(String token) {
        // modified only revokeToken
        System.out.println(token);
    }
}
""",
                    encoding="utf-8",
                )
                _git(repo, "add", "-A")
                _git(repo, "commit", "-m", "chore: update revokeToken logging")
                res2 = index_repository(settings, full=False)
                self.assertEqual(res2["upserted_files"], 1)
                self.assertEqual(res2["reused_symbols"], 1)  # refreshToken reused
                self.assertEqual(res2["embedded_symbols"], 2)  # class + revokeToken re-embedded

                conn = connect(settings.db_path, read_only=True)
                row = conn.execute(
                    "SELECT summary FROM files WHERE path = 'src/main/java/com/demo/TokenService.java'"
                ).fetchone()
                self.assertIsNone(row["summary"])  # Stale summary invalidated!
                conn.close()

                # 3. Dirty working-tree file added & then deleted without committing -> no ghost rows
                ghost = repo / "src/main/java/com/demo/GhostTemp.java"
                ghost.write_text("package com.demo; public class GhostTemp {}", encoding="utf-8")
                res3 = index_repository(settings, full=False)
                self.assertEqual(res3["upserted_files"], 1)
                ghost.unlink()
                res4 = index_repository(settings, full=False)
                self.assertEqual(res4["deleted_files"], 1)

                conn = connect(settings.db_path, read_only=True)
                self.assertIsNone(
                    conn.execute("SELECT path FROM files WHERE path LIKE '%GhostTemp%'").fetchone()
                )
                conn.close()

                # 4. E2E analyze_issue with Pass 1 + Hybrid Retrieval + Pass 2 bounded tools
                analysis = analyze_issue(
                    "Le refresh_token est perdu lors du rafraîchissement.",
                    settings,
                    top_k=8,
                    max_tool_turns=2,
                )
                self.assertEqual(analysis["metrics"]["tool_calls"], 2)
                self.assertEqual(analysis["metrics"]["llm_calls"], 3)
                self.assertIn("TokenService.java", analysis["diagnosis"])
                self.assertEqual(
                    analysis["test_files"],
                    ["src/test/java/com/demo/TokenServiceTest.java"],
                )

                # 5. Leak-free benchmark E2E across all 6 modes
                bench = run_benchmark(settings, limit=5)
                self.assertTrue(bench["cochange_leak_free"])
                self.assertEqual(bench["cases_count"], 1)
                self.assertEqual(
                    set(bench["modes"].keys()),
                    {"fts", "vector", "hybrid_rrf", "hybrid_graph", "intent", "sym_hybrid"},
                )

    def test_repos_diversity_index_smoke(self) -> None:
        """Indexe chaque dépôt réel sous repos/ (quand présent) et valide les invariants.

        Tire parti de la diversité des bases réelles (Java, JS/TS, Vue, JSP,
        CommonJS, Markdown…) sans aucun LLM : embedder déterministe, pas de
        résumés. Vérifie l'indexation complète et la validité des spans de
        symboles - les bugs de bornage A-E (start_line sous-compté, spans
        démesurés, faux positifs) se manifesteraient ici.
        """
        repos_dir = Path(__file__).resolve().parents[1] / "repos"
        if not repos_dir.is_dir():
            self.skipTest("répertoire repos/ absent")
        repos = sorted(p for p in repos_dir.iterdir() if p.is_dir() and (p / ".git").exists())
        if not repos:
            self.skipTest("aucun dépôt git sous repos/")

        for repo in repos:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                settings = Settings(
                    project_root=root,
                    repo_dir=repo,
                    db_path=root / "index.db",
                    cache_dir=root / ".cache",
                    embedding_model="fake-embedder",
                    embedding_dim=16,
                )
                with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                    res = index_repository(settings, full=True)
                self.assertGreater(
                    res["stats"]["files_total"], 0, f"{repo.name} : aucun fichier indexé"
                )

                conn = connect(settings.db_path, read_only=True)
                rows = conn.execute(
                    "SELECT file_path, name, start_line, end_line FROM symbols"
                ).fetchall()
                conn.close()
                self.assertGreater(len(rows), 0, f"{repo.name} : aucun symbole extrait")

                line_cache: dict[str, int] = {}
                for fpath, name, start, end in rows:
                    if start is None:
                        continue  # symboles sans span (imports…) : non bornés
                    if end is None:
                        end = start
                    if fpath not in line_cache:
                        text = (repo / fpath).read_text(encoding="utf-8", errors="replace")
                        line_cache[fpath] = len(text.splitlines())
                    n_lines = line_cache[fpath]
                    self.assertGreaterEqual(start, 1, f"{repo.name}:{fpath}:{name}")
                    self.assertGreaterEqual(end, start, f"{repo.name}:{fpath}:{name}")
                    self.assertLessEqual(
                        end, n_lines, f"{repo.name}:{fpath}:{name} : end {end} > {n_lines}"
                    )

    def test_no_vcs_vue_minified_exclusion_accurate_deleted_count_and_single_export_summary(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "components").mkdir()
            (root / "middleware").mkdir()
            (root / "public" / "draco").mkdir(parents=True)
            (root / ".cache" / "fastembed").mkdir(parents=True)

            (root / "components" / "SiteHeader.vue").write_text(
                "<template><header><h1>Atelier</h1></header></template>\n"
                "<script setup lang=\"ts\">\nconst title = () => 'Atelier'\n</script>\n",
                encoding="utf-8",
            )
            (root / "middleware" / "admin.ts").write_text(
                "export default defineNuxtRouteMiddleware(() => { return '/login' })\n",
                encoding="utf-8",
            )
            # Minified bundle (> 1500 chars on a single line) must be excluded
            (root / "public" / "draco" / "draco_decoder.js").write_text(
                "var a=1;" + ("x();" * 600),
                encoding="utf-8",
            )
            # fastembed cache tag must never be indexed as .tag JSF file
            (root / ".cache" / "fastembed" / "CACHEDIR.TAG").write_text(
                "Signature: 8a477f597d28d172789f06886806bc55\n",
                encoding="utf-8",
            )
            (root / "logo.png").write_bytes(b"\x89PNG\r\n")

            settings = Settings(
                project_root=root,
                repo_dir=root,
                db_path=root / ".iacorrect" / "index.db",
                cache_dir=Path(td) / "ext_cache",
            )
            fake_embedder = _DeterministicEmbedder("fake", settings.cache_dir)
            fake_llm = _ScriptedLLM("http://localhost", "fake")

            res1 = index_repository(
                settings,
                full=True,
                summarize=True,
                max_summaries=20,
                embedder=fake_embedder,
                llm=fake_llm,
            )
            self.assertEqual(res1["head_commit"], "no-vcs")
            self.assertEqual(res1["upserted_files"], 2)
            self.assertEqual(res1["deleted_files"], 0)
            self.assertEqual(res1["summaries_generated"], 2)
            self.assertEqual(res1["summaries_eligible_remaining"], 0)

            conn = connect(settings.db_path, read_only=True)
            paths = {r["path"] for r in conn.execute("SELECT path FROM files")}
            conn.close()
            self.assertEqual(paths, {"components/SiteHeader.vue", "middleware/admin.ts"})

            # Delete admin.ts and add an unsupported .png -> deleted_files must be exactly 1
            (root / "middleware" / "admin.ts").unlink()
            (root / "banner.png").write_bytes(b"\x89PNG\r\n")
            res2 = index_repository(
                settings,
                full=False,
                embedder=fake_embedder,
                llm=fake_llm,
            )
            self.assertEqual(res2["deleted_files"], 1)

    def test_missing_repo_does_not_create_db_and_default_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            settings = Settings(project_root=root)
            self.assertEqual(settings.repo_dir, root.resolve())
            self.assertEqual(settings.db_path, (root / ".iacorrect" / f"{root.name}.db").resolve())
            self.assertFalse(settings.cache_dir.is_relative_to(root.resolve()))

            bad_settings = Settings(
                project_root=root,
                repo_dir=root / "nonexistent_repo",
                db_path=root / ".iacorrect" / "should_not_exist.db",
            )
            with self.assertRaises(FileNotFoundError):
                index_repository(
                    bad_settings,
                    full=True,
                    embedder=_DeterministicEmbedder("fake", bad_settings.cache_dir),
                )
            self.assertFalse(bad_settings.db_path.exists())

            # Verify Git repo indexing inside .iacorrect/ auto-adds .iacorrect/ to .gitignore once
            git_repo = root / "git_auto_gi"
            git_repo.mkdir()
            _git(git_repo, "init")
            _git(git_repo, "config", "user.email", "test@example.com")
            _git(git_repo, "config", "user.name", "Tester")
            (git_repo / "App.java").write_text("class App {}", encoding="utf-8")
            _git(git_repo, "add", ".")
            _git(git_repo, "commit", "-m", "init")

            gi_settings = Settings(
                project_root=git_repo,
                repo_dir=git_repo,
                db_path=git_repo / ".iacorrect" / "index.db",
                cache_dir=root / "ext_cache",
            )
            emb = _DeterministicEmbedder("fake", gi_settings.cache_dir)
            index_repository(gi_settings, full=True, embedder=emb)
            index_repository(gi_settings, full=False, embedder=emb)
            gi_text = (git_repo / ".gitignore").read_text(encoding="utf-8")
            self.assertEqual(gi_text.splitlines().count(".iacorrect/"), 1)

    def test_version_bump_reindex_preserves_unchanged_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            (repo / "OrderService.java").write_text(
                "package com.acme;\n"
                "public class OrderService {\n"
                "    public String submit() {\n"
                '        Logger.log("submit");\n'
                "        return Tokens.create();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            _git(repo, "init")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "config", "user.name", "Tester")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "init")

            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=root / ".iacorrect" / "index.db",
                cache_dir=root / "ext_cache",
            )
            emb = _DeterministicEmbedder("fake", settings.cache_dir)
            index_repository(settings, full=True, embedder=emb)

            # Simule un index résumé avec un EXTRACTOR_VERSION antérieur.
            conn = connect(settings.db_path)
            conn.execute(
                "UPDATE files SET summary = 'Business summary for orders', extractor_version = 1 WHERE path = 'OrderService.java'"
            )
            mcur = conn.execute(
                "INSERT INTO vec_item_map(file_path, item_type, ref_id, content_hash) VALUES (?, 'file_summary', ?, ?)",
                ("OrderService.java", "OrderService.java", "summary:27"),
            )
            conn.execute(
                "INSERT INTO vec_summaries(item_id, embedding, ref_id, file_path) VALUES (?, ?, ?, ?)",
                (mcur.lastrowid, pack_vector([0.5] * 16), "OrderService.java", "OrderService.java"),
            )
            conn.commit()
            conn.close()

            # Ré-indexation incrémentale : la version déclarée du langage
            # (java) est au-dessus de la version stockée (1) → ré-extraction
            # forcée, mais le contenu est inchangé → le summary et son
            # vecteur doivent être préservés (pas de régénération LLM utile).
            index_repository(settings, full=False, embedder=emb)

            conn = connect(settings.db_path)
            row = conn.execute(
                "SELECT summary, extractor_version FROM files WHERE path = 'OrderService.java'"
            ).fetchone()
            self.assertEqual(row["summary"], "Business summary for orders")
            self.assertEqual(row["extractor_version"], expected_version_for("java"))
            vec = conn.execute(
                """
                SELECT v.embedding
                FROM vec_item_map m
                JOIN vec_summaries v ON v.item_id = m.item_id
                WHERE m.file_path = 'OrderService.java' AND m.item_type = 'file_summary'
                """
            ).fetchone()
            self.assertIsNotNone(vec)
            self.assertEqual(vec["embedding"], pack_vector([0.5] * 16))
            rels = {
                r["relation"]
                for r in conn.execute(
                    "SELECT relation FROM type_relations WHERE file_path = 'OrderService.java'"
                )
            }
            self.assertIn("calls", rels)
            conn.close()

    def test_reextraction_preserves_commit_file_refs(self) -> None:
        """Régression : la ré-extraction d'un fichier toujours présent ne doit
        jamais purger ses refs commit→fichier (canal intent). Le sync des
        commits est additif par hash : une purge pendant le batch write
        détruit définitivement le mapping (bug observé sur rtl8821ce :
        1369/1423 refs perdues après un reembed_all)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init")
            (repo / "alpha.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
            (repo / "beta.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "feat: add alpha and beta modules")

            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=root / "data/test.db",
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )

            with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                res1 = index_repository(settings, full=True)
                self.assertGreaterEqual(res1["commits_stored"], 1)

                conn = connect(settings.db_path, read_only=True)
                refs_before = {
                    (r["commit_hash"], r["file_path"])
                    for r in conn.execute("SELECT commit_hash, file_path FROM commit_files")
                }
                conn.close()
                self.assertGreaterEqual(len(refs_before), 2)

                # alpha.py modifié + nouveau commit : alpha.py est ré-extrait
                # (batch write) — ses refs de l'ancien commit doivent survivre.
                (repo / "alpha.py").write_text("def alpha():\n    return 42\n", encoding="utf-8")
                _git(repo, "add", "-A")
                _git(repo, "commit", "-m", "fix: alpha returns 42")
                res2 = index_repository(settings, full=False)
                self.assertEqual(res2["upserted_files"], 1)

                conn = connect(settings.db_path, read_only=True)
                refs_after = {
                    (r["commit_hash"], r["file_path"])
                    for r in conn.execute("SELECT commit_hash, file_path FROM commit_files")
                }
                conn.close()
                self.assertTrue(
                    refs_before.issubset(refs_after),
                    f"refs perdues : {sorted(refs_before - refs_after)}",
                )

                # Suppression réelle : les refs des anciens commits doivent
                # partir. Seule la ref du commit de suppression lui-même peut
                # subsister (git liste le fichier supprimé dans --name-only et
                # le sync additif l'insère) ; le retriever restreint de toute
                # façon aux fichiers indexés.
                (repo / "beta.py").unlink()
                _git(repo, "add", "-A")
                _git(repo, "commit", "-m", "chore: remove beta module")
                del_hash = _git(repo, "rev-parse", "HEAD")
                res3 = index_repository(settings, full=False)
                self.assertEqual(res3["deleted_files"], 1)

                conn = connect(settings.db_path, read_only=True)
                beta_hashes = {
                    r["commit_hash"]
                    for r in conn.execute(
                        "SELECT commit_hash FROM commit_files WHERE file_path = 'beta.py'"
                    )
                }
                alpha_refs = conn.execute(
                    "SELECT COUNT(*) FROM commit_files WHERE file_path = 'alpha.py'"
                ).fetchone()[0]
                conn.close()
                self.assertEqual(beta_hashes, {del_hash})
                self.assertGreaterEqual(alpha_refs, 2)  # les deux commits alpha

    def test_p3_languages_and_unindexed_extensions_e2e(self) -> None:
        """P3 bout-en-bout : les nouveaux langages (css/dart/kotlin) passent
        par index_repository (dispatch → extraction → relations → persistance)
        et `stats.unindexed_extensions` remonte les extensions sans extracteur,
        y compris la préservation de la méta lors d'un run incrémental."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            _git(repo, "init")
            _git(repo, "config", "user.email", "e2e@example.com")
            _git(repo, "config", "user.name", "E2E")

            (repo / "src").mkdir()
            (repo / "src" / "card.css").write_text(
                ".card { color: red; }\n", encoding="utf-8"
            )
            (repo / "src" / "impl.dart").write_text(
                "class Impl extends Base {\n  int value = 0;\n}\n", encoding="utf-8"
            )
            (repo / "src" / "Service.kt").write_text(
                "class Service : Base() {\n    fun go() = 1\n}\n", encoding="utf-8"
            )
            (repo / "docs").mkdir()
            (repo / "docs" / "guide.rst").write_text("Guide", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "feat: p3 languages sample")

            settings = Settings(
                project_root=root,
                repo_dir=repo,
                db_path=root / "data/test.db",
                cache_dir=root / ".cache",
                embedding_model="fake-embedder",
                embedding_dim=16,
            )
            with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                res = index_repository(settings, full=True)

            self.assertEqual(
                res["stats"]["unindexed_extensions"], {".rst": 1}
            )  # seul rejet : aucun extracteur .rst

            conn = connect(settings.db_path, read_only=True)
            langs = {
                r["path"]: r["language"] for r in conn.execute("SELECT path, language FROM files")
            }
            self.assertEqual(langs["src/card.css"], "css")
            self.assertEqual(langs["src/impl.dart"], "dart")
            self.assertEqual(langs["src/Service.kt"], "kotlin")
            self.assertNotIn("docs/guide.rst", langs)  # rejeté, pas indexé
            rels = {
                (r["source_class"], r["relation"], r["target_type"])
                for r in conn.execute(
                    "SELECT source_class, relation, target_type FROM type_relations"
                )
            }
            self.assertIn(("Impl", "extends", "Base"), rels)  # Dart extends
            self.assertIn(("Service", "extends", "Base"), rels)  # Kotlin ctor → extends
            conn.close()

            # Run incrémental (fichier modifié) : la méta unindexed_extensions
            # du run précédent est conservée (le chemin VCS ne la collecte pas).
            (repo / "src" / "card.css").write_text(
                ".card { color: blue; }\n", encoding="utf-8"
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-m", "fix: card color")
            with patch("iacorrect.indexer.make_embedder", _fake_make_embedder):
                res2 = index_repository(settings, full=False)
            self.assertEqual(res2["stats"]["unindexed_extensions"], {".rst": 1})


if __name__ == "__main__":
    unittest.main()
