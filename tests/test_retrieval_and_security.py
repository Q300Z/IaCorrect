"""Unit tests for HybridRetriever, Pass 2 security, range coverage, and Repo Map."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from iacorrect.analyzer import (
    _exec_pass2_tool,
    _is_range_covered,
    analyze_issue,
    build_repo_map,
)
from iacorrect.config import Settings
from iacorrect.db import connect, init_schema, split_identifier_tokens
from iacorrect.embeddings import pack_vector
from iacorrect.fs_tools import read_source_slice
from iacorrect.retriever import HybridRetriever, resolve_allowed_roles


class TestResolveAllowedRoles(unittest.TestCase):
    """Lot E : résolution du jeu de rôles de recherche — code seul par défaut."""

    def test_default_is_code_only(self) -> None:
        self.assertEqual(resolve_allowed_roles(False, False, None), ("code",))

    def test_include_tests_adds_test_role(self) -> None:
        self.assertEqual(resolve_allowed_roles(True, False, None), ("code", "test"))

    def test_include_docs_adds_doc_role(self) -> None:
        self.assertEqual(resolve_allowed_roles(False, True, None), ("code", "doc"))

    def test_all_roles_adds_tests_and_docs(self) -> None:
        self.assertEqual(resolve_allowed_roles(True, True, None), ("code", "test", "doc"))

    def test_config_role_never_included(self) -> None:
        """Lot E : l'ancien rôle « config » n'est plus inclus par --include-tests."""
        for flags in ((False, False), (True, False), (False, True), (True, True)):
            self.assertNotIn("config", resolve_allowed_roles(*flags, None))

    def test_explicit_roles_short_circuit(self) -> None:
        """Appelants internes (analyzer, benchmark) : le tuple explicite prime."""
        self.assertEqual(resolve_allowed_roles(True, True, ("test",)), ("test",))


class _FakeEmbedder:
    dim = 4

    def embed_query(self, text: str) -> list[float]:
        low = text.lower()
        if "dpop" in low or "proof" in low:
            return [1.0, 0.0, 0.0, 0.0]
        return [0.0, 1.0, 0.0, 0.0]


class TestRetrievalAndSecurity(unittest.TestCase):
    def test_path_traversal_blocked_in_slice_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "App.java").write_text("class App {}\n", encoding="utf-8")

            txt, s, e = read_source_slice(root, "/etc/passwd", 1, 10)
            self.assertIn("access denied", txt)
            self.assertEqual((s, e), (0, 0))

            txt2, _, _ = read_source_slice(root, "../../etc/passwd", 1, 10)
            self.assertIn("access denied", txt2)

            conn = connect(root / "db.sqlite")
            init_schema(conn, 4)
            retriever = HybridRetriever(conn, _FakeEmbedder())  # type: ignore[arg-type]
            res = _exec_pass2_tool(
                "read_lines",
                {"file_path": "/etc/passwd", "start_line": 1, "end_line": 5},
                retriever,
                root,
            )
            self.assertIn("access denied", res)
            res2 = _exec_pass2_tool(
                "read_symbol",
                {"file_path": "../secret.txt", "symbol_name": "foo"},
                retriever,
                root,
            )
            self.assertIn("invalid path", res2)
            conn.close()

    def test_is_range_covered_and_repo_map_decimal_sentence(self) -> None:
        self.assertFalse(_is_range_covered(200, 230, [(1, 150)]))
        self.assertTrue(_is_range_covered(10, 40, [(1, 150)]))

        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "rm.db")
            init_schema(conn, 4)
            for mod in ("mod-a", "mod-b", "mod-c"):
                for i in range(10):
                    fp = f"{mod}/File{i}.java"
                    conn.execute(
                        "INSERT INTO files(path, content_hash, language, file_role, package_name, summary) VALUES (?, 'h', 'java', 'code', 'pkg', ?)",
                        (fp, "Implémente le protocole OAuth 2.0 complet. Détails techniques."),
                    )
                    conn.execute(
                        "INSERT INTO symbols(file_path, parent_name, name, symbol_type, signature, doc, body_preview, start_line, end_line, content_hash) VALUES (?, '', 'File', 'class', 'class File', '', '', 1, 10, 'h')",
                        (fp,),
                    )
            conn.commit()
            rm = build_repo_map(conn, max_lines=20)
            lines = rm.splitlines()
            self.assertLessEqual(len(lines), 20)
            self.assertIn("OAuth 2.0 complet", rm)
            self.assertIn("### Module: mod-a", rm)
            self.assertIn("### Module: mod-b", rm)
            self.assertIn("### Module: mod-c", rm)
            conn.close()

    def test_retriever_separated_knns_exact_refs_impls_and_test_roles(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "ret.db")
            init_schema(conn, 4)

            files = [
                ("src/main/DPoPProofCreator.java", "code", "com.sec"),
                ("src/main/DefaultDPoPProofCreator.java", "code", "com.sec"),
                ("src/main/OAuth20Service.java", "code", "com.oauth"),
                ("src/test/DPoPTest.java", "test", "com.sec"),
            ]
            for fp, role, pkg in files:
                conn.execute(
                    "INSERT INTO files(path, content_hash, language, file_role, package_name) VALUES (?, 'h', 'java', ?, ?)",
                    (fp, role, pkg),
                )

            conn.execute(
                "INSERT INTO type_relations(file_path, source_class, relation, target_type) VALUES ('src/main/DefaultDPoPProofCreator.java', 'DefaultDPoPProofCreator', 'implements', 'DPoPProofCreator')"
            )

            syms = [
                (
                    1,
                    "src/main/DPoPProofCreator.java",
                    "",
                    "DPoPProofCreator",
                    "interface",
                    "interface DPoPProofCreator",
                    1,
                    10,
                    [1.0, 0.0, 0.0, 0.0],
                ),
                (
                    2,
                    "src/main/DefaultDPoPProofCreator.java",
                    "DefaultDPoPProofCreator",
                    "DefaultDPoPProofCreator",
                    "constructor",
                    "public DefaultDPoPProofCreator()",
                    5,
                    8,
                    [1.0, 0.0, 0.0, 0.0],
                ),
                (
                    3,
                    "src/main/DefaultDPoPProofCreator.java",
                    "DefaultDPoPProofCreator",
                    "createProof",
                    "method",
                    "String createProof()",
                    10,
                    40,
                    [1.0, 0.0, 0.0, 0.0],
                ),
                (
                    4,
                    "src/main/OAuth20Service.java",
                    "OAuth20Service",
                    "refreshAccessToken",
                    "method",
                    "void refreshAccessToken()",
                    20,
                    45,
                    [0.0, 1.0, 0.0, 0.0],
                ),
                (
                    5,
                    "src/main/OAuth20Service.java",
                    "OAuth20Service",
                    "getAccessToken",
                    "method",
                    "void getAccessToken()",
                    50,
                    52,
                    [0.0, 1.0, 0.0, 0.0],
                ),
                (
                    6,
                    "src/test/DPoPTest.java",
                    "DPoPTest",
                    "testProof",
                    "method",
                    "void testProof()",
                    1,
                    20,
                    [1.0, 0.0, 0.0, 0.0],
                ),
            ]
            for sid, fp, parent, name, stype, sig, sl, el, vec in syms:
                conn.execute(
                    "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, doc, body_preview, start_line, end_line, content_hash) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?)",
                    (sid, fp, parent, name, stype, sig, sig, sl, el, f"h{sid}"),
                )
                conn.execute(
                    "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, doc, body_preview, tokens) VALUES (?, ?, ?, ?, ?, '', ?, ?)",
                    (
                        sid,
                        fp,
                        parent,
                        name,
                        sig,
                        sig,
                        split_identifier_tokens(f"{fp} {parent} {name} {sig}"),
                    ),
                )
                conn.execute(
                    "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) VALUES (?, ?, 'symbol', ?, ?)",
                    (sid, fp, str(sid), f"h{sid}"),
                )
                conn.execute(
                    "INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path) VALUES (?, ?, ?, ?)",
                    (sid, pack_vector(vec), str(sid), fp),
                )

            conn.execute(
                "INSERT INTO fts_ui(file_path, kind, key, text) VALUES ('src/main/OAuth20Service.java', 'literal', 'msg', 'or else fail')"
            )
            conn.commit()

            ret = HybridRetriever(conn, _FakeEmbedder())  # type: ignore[arg-type]

            # 1. Prebuilt FTS query with OR must NOT match "or else fail" in fts_ui
            ui_hits = ret._fts_ui_search(
                '"refreshaccesstoken" OR "token"', 10, ("code",), prebuilt_fts=True
            )
            self.assertEqual(ui_hits, [])

            # 2. Exact find_references does not pull unrelated getAccessToken and supports Class.method
            refs = ret.find_references("refreshAccessToken")
            self.assertEqual([r["name"] for r in refs], ["refreshAccessToken"])
            refs_qual = ret.find_references("OAuth20Service.refreshAccessToken")
            self.assertEqual([r["name"] for r in refs_qual], ["refreshAccessToken"])

            # 3. find_implementations resolves interface -> concrete class
            impls = ret.find_implementations("DPoPProofCreator")
            self.assertEqual(impls[0]["source_class"], "DefaultDPoPProofCreator")

            # 4. roles=("test",) returns only test files
            t_hits = ret.search_files("dpop proof", mode="hybrid_rrf", top_k=5, roles=("test",))
            self.assertEqual([h.file_path for h in t_hits], ["src/test/DPoPTest.java"])

            # 5. Business method createProof outranks trivial constructor in same file
            s_hits = ret.search_symbols("dpop proof", top_k=6, roles=("code",))
            dpop_names = [
                h.symbol_name
                for h in s_hits
                if h.file_path.endswith("DefaultDPoPProofCreator.java")
            ]
            self.assertEqual(dpop_names[0], "createProof")
            conn.close()

    def test_search_scope_hard_filter_with_global_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "scope.db")
            init_schema(conn, 4)

            files = [
                ("src/main/AuthService.java", "code", "com.app"),
                ("src/main/TokenStore.java", "code", "com.app"),
                ("src/main/KeyStore.java", "code", "com.app"),
                ("src/test/AuthServiceTest.java", "test", "com.app"),
            ]
            for fp, role, pkg in files:
                conn.execute(
                    "INSERT INTO files(path, content_hash, language, file_role, package_name) VALUES (?, 'h', 'java', ?, ?)",
                    (fp, role, pkg),
                )

            syms = [
                (
                    1,
                    "src/main/AuthService.java",
                    "AuthService",
                    "refreshToken",
                    "void refreshToken()",
                    [1.0, 0.0, 0.0, 0.0],
                ),
                (
                    2,
                    "src/main/TokenStore.java",
                    "TokenStore",
                    "storeToken",
                    "void storeToken()",
                    [1.0, 0.0, 0.0, 0.0],
                ),
                (
                    3,
                    "src/main/KeyStore.java",
                    "KeyStore",
                    "loadKey",
                    "void loadKey()",
                    [0.0, 1.0, 0.0, 0.0],
                ),
                (
                    4,
                    "src/test/AuthServiceTest.java",
                    "AuthServiceTest",
                    "testRefresh",
                    "void testRefresh()",
                    [1.0, 0.0, 0.0, 0.0],
                ),
            ]
            for sid, fp, parent, name, sig, vec in syms:
                conn.execute(
                    "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, doc, body_preview, start_line, end_line, content_hash) VALUES (?, ?, ?, ?, 'method', ?, '', ?, 1, 10, ?)",
                    (sid, fp, parent, name, sig, sig, f"h{sid}"),
                )
                conn.execute(
                    "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, doc, body_preview, tokens) VALUES (?, ?, ?, ?, ?, '', ?, ?)",
                    (
                        sid,
                        fp,
                        parent,
                        name,
                        sig,
                        sig,
                        split_identifier_tokens(f"{fp} {parent} {name} {sig}"),
                    ),
                )
                conn.execute(
                    "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) VALUES (?, ?, 'symbol', ?, ?)",
                    (sid, fp, str(sid), f"h{sid}"),
                )
                conn.execute(
                    "INSERT INTO vec_symbols(item_id, embedding, ref_id, file_path) VALUES (?, ?, ?, ?)",
                    (sid, pack_vector(vec), str(sid), fp),
                )
            conn.commit()

            ret = HybridRetriever(conn, _FakeEmbedder())  # type: ignore[arg-type]

            # 1. Sans périmètre : la recherche globale renvoie des résultats.
            base = ret.search_files("refresh token", mode="hybrid_rrf", top_k=10)
            self.assertTrue(base)

            # 2. Périmètre large (>= scope_min_results dans src/main) : filtrage dur.
            scoped = ret.search_files(
                "refresh token", mode="hybrid_rrf", top_k=10, search_scope=["src/main"]
            )
            self.assertTrue(scoped)
            self.assertTrue(all(h.file_path.startswith("src/main/") for h in scoped))

            # 3. Périmètre hors index (0 résultat) : repli global, identique à la base.
            fb = ret.search_files(
                "refresh token", mode="hybrid_rrf", top_k=10, search_scope=["docs/nowhere"]
            )
            self.assertEqual([h.file_path for h in fb], [h.file_path for h in base])

            # 4. Périmètre trop étroit (< scope_min_results) : repli global aussi.
            fb2 = ret.search_files(
                "refresh token", mode="hybrid_rrf", top_k=10, search_scope=["src/test"]
            )
            self.assertEqual([h.file_path for h in fb2], [h.file_path for h in base])

            # 5. search_symbols respecte le périmètre (3 symboles dans src/main).
            sym_scoped = ret.search_symbols("refresh token", top_k=10, search_scope=["src/main"])
            self.assertTrue(sym_scoped)
            self.assertTrue(all(h.file_path.startswith("src/main/") for h in sym_scoped))
            conn.close()

    def test_graph_neighbors_follows_calls_relation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            conn = connect(Path(td) / "calls.db")
            init_schema(conn, 4)

            for sid, fp, cls in (
                (1, "src/main/AService.java", "AService"),
                (2, "src/main/Logger.java", "Logger"),
            ):
                conn.execute(
                    "INSERT INTO files(path, content_hash, language, file_role, package_name) VALUES (?, 'h', 'java', 'code', 'com.app')",
                    (fp,),
                )
                conn.execute(
                    "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, doc, body_preview, start_line, end_line, content_hash) VALUES (?, ?, '', ?, 'class', ?, '', '', 1, 5, ?)",
                    (sid, fp, cls, f"class {cls}", f"h{cls}"),
                )
            conn.execute(
                "INSERT INTO type_relations(file_path, source_class, relation, target_type) VALUES ('src/main/AService.java', 'AService', 'calls', 'Logger')"
            )
            conn.commit()

            ret = HybridRetriever(conn, _FakeEmbedder())  # type: ignore[arg-type]
            neighbors = {
                fp: src
                for fp, _bonus, src in ret._graph_neighbors(["src/main/AService.java"], ("code",))
            }
            self.assertEqual(neighbors.get("src/main/Logger.java"), "type_graph")

            # Contrôle : sans la ligne `calls`, l'arête vers Logger disparaît.
            conn.execute("DELETE FROM type_relations")
            conn.commit()
            neighbors2 = {
                fp
                for fp, _bonus, _src in ret._graph_neighbors(["src/main/AService.java"], ("code",))
            }
            self.assertNotIn("src/main/Logger.java", neighbors2)
            conn.close()

    def test_commit_intent_channel_and_leave_one_out(self) -> None:
        """Le canal intent classe les fichiers par similarité de message de commit.

        exclude_commit implante le leave-one-out du benchmark : le commit du
        cas (dont le message EST la requête) ne doit pas répondre.
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "intent.db"
            conn = connect(db)
            init_schema(conn, 4)

            for fp in ("src/DpopService.java", "src/TokenService.java"):
                conn.execute(
                    "INSERT INTO files(path, content_hash, file_role) VALUES (?, ?, 'code')",
                    (fp, f"h-{fp}"),
                )
            # c1 : message proche de la requête -> vecteur [1,0,0,0]
            conn.execute(
                "INSERT INTO commits(hash, message, committed_at) VALUES (?, ?, ?)",
                ("c1", "add dpop proof validation", "2024-01-01T00:00:00Z"),
            )
            conn.execute("INSERT INTO commit_files VALUES ('c1', 'src/DpopService.java')")
            conn.execute(
                "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) "
                "VALUES (1, '', 'commit', 'c1', 'c1')"
            )
            conn.execute(
                "INSERT INTO vec_commits(item_id, embedding, ref_id) VALUES (1, ?, 'c1')",
                (pack_vector([1.0, 0.0, 0.0, 0.0]),),
            )
            # c2 : sujet différent -> vecteur [0,1,0,0]
            conn.execute(
                "INSERT INTO commits(hash, message, committed_at) VALUES (?, ?, ?)",
                ("c2", "fix token cache refresh", "2024-01-02T00:00:00Z"),
            )
            conn.execute("INSERT INTO commit_files VALUES ('c2', 'src/TokenService.java')")
            conn.execute(
                "INSERT INTO vec_item_map(item_id, file_path, item_type, ref_id, content_hash) "
                "VALUES (2, '', 'commit', 'c2', 'c2')"
            )
            conn.execute(
                "INSERT INTO vec_commits(item_id, embedding, ref_id) VALUES (2, ?, 'c2')",
                (pack_vector([0.0, 1.0, 0.0, 0.0]),),
            )
            conn.commit()

            ret = HybridRetriever(conn, _FakeEmbedder())  # type: ignore[arg-type]

            hits = ret._commit_intent_search("dpop proof validation", k=5, roles=("code",))
            # k est une borne haute, pas un cutoff : les 2 commits matchent,
            # triés par distance (c1 = requête dpop, c2 = autre sujet).
            self.assertEqual(
                [h["file_path"] for h in hits],
                ["src/DpopService.java", "src/TokenService.java"],
            )
            self.assertEqual(hits[0]["commit_hash"], "c1")
            self.assertIn("dpop", hits[0]["commit_message"])

            # Leave-one-out : exclure c1, c2 répond à la place.
            hits_loo = ret._commit_intent_search(
                "dpop proof validation", k=5, roles=("code",), exclude_commit="c1"
            )
            self.assertEqual([h["file_path"] for h in hits_loo], ["src/TokenService.java"])
            conn.close()


class TestAnalyzePass1ScopeWiring(unittest.TestCase):
    """Pass-1 ``likely_paths`` is wired as a hard ``search_scope`` on the main channels."""

    def test_pass1_scope_reaches_main_channels_but_not_tests(self) -> None:
        recorded: list[tuple[str, list[str] | None, tuple[str, ...] | None]] = []
        orig_symbols = HybridRetriever.search_symbols
        orig_files = HybridRetriever.search_files

        def spy_symbols(self, **kwargs):
            recorded.append(("symbols", kwargs.get("search_scope"), kwargs.get("roles")))
            return orig_symbols(self, **kwargs)

        def spy_files(self, **kwargs):
            recorded.append(("files", kwargs.get("search_scope"), kwargs.get("roles")))
            return orig_files(self, **kwargs)

        class _FakeLLM:
            """Deterministic double: fixed Pass-1 prediction, immediate final answer."""

            def chat_json(self, system, user, max_tokens=1024, disable_thinking=True, usage=None):
                return {
                    "kind": "bug",
                    "problem": "refresh_token écrasé par null",
                    "intent": "corriger le rafraîchissement OAuth2",
                    "exact_terms": ["refreshToken"],
                    "keywords": ["refresh", "token", "oauth"],
                    "semantic_query": "OAuth2 refresh token overwritten with null",
                    "likely_paths": ["src/main"],
                }

            def chat_raw(
                self, messages, tools=None, max_tokens=1024, temperature=0.1, disable_thinking=True
            ):
                return {"content": "diagnostic factice", "tool_calls": None}, {}

            def chat(
                self,
                system,
                user,
                max_tokens=1024,
                temperature=0.1,
                disable_thinking=False,
                usage=None,
            ):
                return "diagnostic factice"

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conn = connect(root / "scope.db")
            init_schema(conn, 4)
            files = [
                ("src/main/AuthService.java", "code"),
                ("src/main/TokenStore.java", "code"),
                ("src/test/AuthServiceTest.java", "test"),
            ]
            for idx, (fp, role) in enumerate(files, start=1):
                stem = Path(fp).stem
                conn.execute(
                    "INSERT INTO files(path, content_hash, language, file_role, package_name) "
                    "VALUES (?, 'h', 'java', ?, 'com.app')",
                    (fp, role),
                )
                conn.execute(
                    "INSERT INTO symbols(id, file_path, parent_name, name, symbol_type, signature, "
                    "doc, body_preview, start_line, end_line, content_hash) "
                    "VALUES (?, ?, ?, ?, 'method', ?, '', ?, 1, 10, ?)",
                    (idx, fp, stem, f"op{idx}", f"void op{idx}()", f"void op{idx}()", f"h{idx}"),
                )
                conn.execute(
                    "INSERT INTO fts_symbols(symbol_id, file_path, parent_name, name, signature, "
                    "doc, body_preview, tokens) VALUES (?, ?, ?, ?, ?, '', ?, ?)",
                    (
                        idx,
                        fp,
                        stem,
                        f"op{idx}",
                        f"void op{idx}()",
                        f"void op{idx}()",
                        split_identifier_tokens(f"{fp} op{idx} refresh token"),
                    ),
                )
                (root / fp).parent.mkdir(parents=True, exist_ok=True)
                (root / fp).write_text(
                    f"class {stem} {{ void op{idx}() {{}} }}\n", encoding="utf-8"
                )
            conn.commit()
            conn.close()

            settings = Settings(project_root=root, db_path=root / "scope.db")
            with (
                mock.patch.object(HybridRetriever, "search_symbols", spy_symbols),
                mock.patch.object(HybridRetriever, "search_files", spy_files),
            ):
                res = analyze_issue(
                    "Le refresh_token est écrasé par null",
                    settings,
                    top_k=5,
                    embedder=_FakeEmbedder(),  # type: ignore[arg-type]
                    llm=_FakeLLM(),  # type: ignore[arg-type]
                )

        self.assertEqual(res["diagnosis"], "diagnostic factice")
        # Exactly three searches: symbols + main files (scoped), tests (unscoped).
        self.assertEqual(len(recorded), 3)
        sym = next(r for r in recorded if r[0] == "symbols")
        main_files = [r for r in recorded if r[0] == "files" and r[2] != ("test",)]
        test_files = [r for r in recorded if r[0] == "files" and r[2] == ("test",)]
        self.assertEqual(sym[1], ["src/main"])
        self.assertEqual(len(main_files), 1)
        self.assertEqual(main_files[0][1], ["src/main"])
        self.assertEqual(len(test_files), 1)
        self.assertIsNone(test_files[0][1])

if __name__ == "__main__":
    unittest.main()
