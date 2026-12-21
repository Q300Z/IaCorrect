"""Jetons Bearer pour les LLM et les embeddings (``[llm].api_key``,
``[embeddings].api_key``, profils, indirecte ``env:NOM``).

Comportements verrouillés :
- :func:`iacorrect.config.resolve_secret` : passe brute, résolution ``env:NOM``,
  absence → ``None`` + warning stderr ;
- :class:`iacorrect.llm.LLMClient` : en-tête ``Authorization: Bearer`` posé
  quand un jeton est fourni, absent sinon ;
- ``Settings`` : résolution dans ``__post_init__`` + le rôle résumés hérite du
  jeton principal quand les deux rôles pointent sur le même serveur ;
- parsing toml ``[llm]`` → ``WorkspaceConfig`` → ``Settings`` ;
- profils : ``api_key`` (pose les deux rôles) / ``summary_api_key`` (prime
  pour les résumés), clés déclarées dans ``PROFILE_KEYS``.

Hermeticité : aucun réseau réel — MockTransport pour HTTP, variables
d'environnement via ``mock.patch.dict``.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import httpx

from iacorrect.config import Settings, WorkspaceConfig, resolve_secret
from iacorrect.inference import PROFILE_KEYS, apply_profile_values
from iacorrect.llm import LLMClient

_OK_BODY = {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}


def _base_settings(**kwargs) -> Settings:
    return Settings(
        repo_dir=Path("/tmp/x"),
        db_path=Path("/tmp/x/index.db"),
        cache_dir=Path("/tmp/x/cache"),
        **kwargs,
    )


class TestResolveSecret(unittest.TestCase):
    def test_raw_value_passthrough(self) -> None:
        self.assertEqual(resolve_secret("qp-abc"), "qp-abc")

    def test_none_and_blank_normalize_to_none(self) -> None:
        self.assertIsNone(resolve_secret(None))
        self.assertIsNone(resolve_secret(""))
        self.assertIsNone(resolve_secret("   "))

    def test_env_indirection(self) -> None:
        with mock.patch.dict(os.environ, {"MY_SECRET": "tok123"}):
            self.assertEqual(resolve_secret("env:MY_SECRET"), "tok123")

    def test_missing_env_var_warns_and_returns_none(self) -> None:
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(buf):
            self.assertIsNone(resolve_secret("env:ABSENT_XYZ"))
        self.assertIn("ABSENT_XYZ", buf.getvalue())


class TestLLMClientAuthHeader(unittest.TestCase):
    def _client(self, api_key: str | None) -> tuple[LLMClient, dict]:
        seen: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json=_OK_BODY)

        client = LLMClient("http://mock.local/v1", "m", api_key=api_key)
        # MockTransport remplace le transport ; les en-têtes par défaut
        # (dont l'éventuel Bearer) sont conservés sur le client substitué.
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
            headers=dict(client._client.headers),
        )
        return client, seen

    def test_bearer_header_sent(self) -> None:
        client, seen = self._client("tok123")
        client.chat("sys", "usr")
        self.assertEqual(seen["auth"], "Bearer tok123")

    def test_no_auth_header_without_key(self) -> None:
        client, seen = self._client(None)
        client.chat("sys", "usr")
        self.assertIsNone(seen["auth"])


class TestSettingsApiKeys(unittest.TestCase):
    def test_env_indirection_resolved_in_post_init(self) -> None:
        with mock.patch.dict(os.environ, {"MY_TOK": "tok-xyz"}):
            s = _base_settings(llm_api_key="env:MY_TOK")
        self.assertEqual(s.llm_api_key, "tok-xyz")

    def test_summary_inherits_main_key_when_same_server(self) -> None:
        s = _base_settings(
            llm_base_url="https://llm.example/v1",
            summary_llm_base_url="https://llm.example/v1",
            llm_api_key="tok",
        )
        self.assertEqual(s.summary_llm_api_key, "tok")

    def test_summary_key_not_inherited_for_different_server(self) -> None:
        s = _base_settings(
            llm_base_url="https://llm.example/v1",
            summary_llm_base_url="http://localhost:11434/v1",
            llm_api_key="tok",
        )
        self.assertIsNone(s.summary_llm_api_key)

    def test_explicit_summary_key_wins(self) -> None:
        s = _base_settings(
            llm_base_url="https://llm.example/v1",
            summary_llm_base_url="https://llm.example/v1",
            llm_api_key="main",
            summary_llm_api_key="sum",
        )
        self.assertEqual(s.summary_llm_api_key, "sum")

    def test_embedding_key_resolved_in_post_init(self) -> None:
        with mock.patch.dict(os.environ, {"EMB_TOK": "et"}):
            s = _base_settings(embedding_api_key="env:EMB_TOK")
        self.assertEqual(s.embedding_api_key, "et")

    def test_embedding_inherits_llm_key_when_same_server(self) -> None:
        s = _base_settings(
            llm_base_url="https://srv.example/v1",
            embedding_url="https://srv.example/v1",
            llm_api_key="tok",
        )
        self.assertEqual(s.embedding_api_key, "tok")

    def test_embedding_key_not_inherited_for_different_server(self) -> None:
        s = _base_settings(
            llm_base_url="https://srv.example/v1",
            embedding_url="http://localhost:11434/v1",
            llm_api_key="tok",
        )
        self.assertIsNone(s.embedding_api_key)

    def test_explicit_embedding_key_wins_over_inheritance(self) -> None:
        s = _base_settings(
            llm_base_url="https://srv.example/v1",
            embedding_url="https://srv.example/v1",
            llm_api_key="llm",
            embedding_api_key="emb",
        )
        self.assertEqual(s.embedding_api_key, "emb")

    def test_from_toml_embedding_api_key_flows_to_settings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "iacorrect.toml"
            toml_path.write_text(
                '[embeddings]\n'
                'base_url = "https://emb.example/v1"\n'
                'model = "m"\n'
                'api_key = "env:EMB_TOML_TOK"\n'
                '[projects.p]\n'
                'path = "."\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"EMB_TOML_TOK": "emb-tok"}):
                ws = WorkspaceConfig.from_toml(toml_path)
                # WorkspaceConfig conserve la valeur brute (indirecte).
                self.assertEqual(ws.embedding_api_key, "env:EMB_TOML_TOK")
                s = ws.settings_for_project("p")
            self.assertEqual(s.embedding_api_key, "emb-tok")

    def test_from_toml_api_key_flows_to_settings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            toml_path = Path(td) / "iacorrect.toml"
            toml_path.write_text(
                '[llm]\n'
                'base_url = "https://llm.example/v1"\n'
                'model = "m"\n'
                'api_key = "env:MY_TOML_TOK"\n'
                '[projects.p]\n'
                'path = "."\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"MY_TOML_TOK": "toml-tok"}):
                ws = WorkspaceConfig.from_toml(toml_path)
                # WorkspaceConfig conserve la valeur brute (indirecte) ;
                # la résolution ``env:`` a lieu dans Settings.
                self.assertEqual(ws.llm_api_key, "env:MY_TOML_TOK")
                s = ws.settings_for_project("p")
            self.assertEqual(s.llm_api_key, "toml-tok")
            # summary_base_url absent → base_url → héritage du jeton principal.
            self.assertEqual(s.summary_llm_api_key, "toml-tok")


class TestProfileApiKeys(unittest.TestCase):
    def test_profile_keys_declared(self) -> None:
        self.assertIn("api_key", PROFILE_KEYS)
        self.assertIn("summary_api_key", PROFILE_KEYS)

    def test_profile_api_key_sets_both_roles(self) -> None:
        s = _base_settings()
        with mock.patch.dict(os.environ, {"PROF_TOK": "pt"}):
            apply_profile_values(s, {"api_key": "env:PROF_TOK"})
        self.assertEqual(s.llm_api_key, "pt")
        self.assertEqual(s.summary_llm_api_key, "pt")

    def test_profile_embedding_api_key(self) -> None:
        s = _base_settings()
        with mock.patch.dict(os.environ, {"EMB_PROF": "ep"}):
            apply_profile_values(s, {"embedding_api_key": "env:EMB_PROF"})
        self.assertEqual(s.embedding_api_key, "ep")

    def test_profile_summary_api_key_overrides(self) -> None:
        s = _base_settings()
        with mock.patch.dict(os.environ, {"MAIN": "m1", "SUM": "s1"}):
            apply_profile_values(s, {"api_key": "env:MAIN", "summary_api_key": "env:SUM"})
        self.assertEqual(s.llm_api_key, "m1")
        self.assertEqual(s.summary_llm_api_key, "s1")


if __name__ == "__main__":
    unittest.main()