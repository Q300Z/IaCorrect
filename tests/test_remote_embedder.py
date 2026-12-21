"""Unit tests for RemoteEmbedder (OpenAI-compatible HTTP embeddings), make_embedder,
and the effective embedding identity guard (config.effective_embedding_model)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from hermeticity import no_gpu_autodetect

from iacorrect.config import Settings, effective_embedding_model
from iacorrect.embeddings import (
    Embedder,
    RemoteEmbedder,
    RemoteEmbedderError,
    make_embedder,
)


def _mocked(handler) -> RemoteEmbedder:
    """RemoteEmbedder wired to a MockTransport (same pattern as test_llm.py)."""
    emb = RemoteEmbedder("http://mock.local/v1", max_retries=2)
    emb._client = httpx.Client(transport=httpx.MockTransport(handler))
    return emb


def _ok_resp(vectors: list[list[float]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "text-embedding",
            "object": "list",
            "data": [
                {"index": i, "object": "embedding", "embedding": vec}
                for i, vec in enumerate(vectors)
            ],
        },
    )


class TestRemoteEmbedder(unittest.TestCase):
    def test_endpoint_normalization(self) -> None:
        self.assertEqual(RemoteEmbedder("http://h/v1").endpoint, "http://h/v1/embeddings")
        self.assertEqual(RemoteEmbedder("http://h/v1/").endpoint, "http://h/v1/embeddings")
        self.assertEqual(
            RemoteEmbedder("http://h/v1/embeddings").endpoint, "http://h/v1/embeddings"
        )

    def test_model_name_matches_effective_identity(self) -> None:
        # The identity stored in index metadata must match effective_embedding_model
        # (raw URL without the /embeddings suffix), otherwise the indexer guard and
        # the metadata would disagree and force endless rebuilds.
        url = "http://h/v1"
        self.assertEqual(
            RemoteEmbedder(url).model_name, effective_embedding_model(Settings(embedding_url=url))
        )
        self.assertEqual(RemoteEmbedder(url + "/").model_name, "remote:http://h/v1")

    def test_embed_passages_batches_and_preserves_order(self) -> None:
        seen_batches: list[list[str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            texts = body["input"]
            seen_batches.append(texts)
            self.assertEqual(body["model"], "text-embedding")
            # Server replies out of order: client must re-sort on "index".
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": len(texts) - 1 - i, "embedding": [float(len(t))]}
                        for i, t in enumerate(texts)
                    ]
                },
            )

        emb = _mocked(handler)
        texts = [f"text{i}" for i in range(5)]
        out = emb.embed_passages(texts, batch_size=2)

        self.assertEqual(len(out), 5)
        self.assertEqual([len(b) for b in seen_batches], [2, 2, 1])
        # Order follows the input (vector content encodes text length).
        self.assertEqual([vec[0] for vec in out], [float(len(t)) for t in texts])

    def test_embed_query(self) -> None:
        emb = _mocked(lambda _request: _ok_resp([[0.5, 0.25]]))
        self.assertEqual(emb.embed_query("hello"), [0.5, 0.25])

    def test_dim_probes_server(self) -> None:
        emb = _mocked(lambda _request: _ok_resp([[0.1] * 8]))
        self.assertEqual(emb.dim, 8)

    def test_retries_on_500_then_succeeds(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(500, text="boom")
            return _ok_resp([[0.1, 0.2]])

        emb = _mocked(handler)
        with patch("iacorrect.embeddings.time.sleep") as sleep_mock:
            out = emb.embed_passages(["a"])
        self.assertEqual(out, [[0.1, 0.2]])
        self.assertEqual(calls, 2)
        sleep_mock.assert_called_once()

    def test_retries_exhausted_raises(self) -> None:
        emb = _mocked(lambda _request: httpx.Response(503, text="down"))
        with patch("iacorrect.embeddings.time.sleep"), self.assertRaises(RemoteEmbedderError):
            emb.embed_query("a")

    def test_client_error_raises_without_retry(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(400, text="input too large")

        emb = _mocked(handler)
        with self.assertRaises(RemoteEmbedderError) as ctx:
            emb.embed_query("a")
        self.assertEqual(calls, 1)  # 4xx is not retried
        self.assertIn("input too large", str(ctx.exception))

    def test_transport_error_retries_then_raises(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.ConnectError("refused")

        emb = _mocked(handler)
        with patch("iacorrect.embeddings.time.sleep"), self.assertRaises(RemoteEmbedderError):
            emb.embed_query("a")
        self.assertEqual(calls, 3)  # max_retries=2 -> 3 attempts total

    def test_malformed_response_raises(self) -> None:
        emb = _mocked(lambda _request: httpx.Response(200, json={"unexpected": True}))
        with self.assertRaises(RemoteEmbedderError):
            emb.embed_query("a")

    def test_empty_input_short_circuits(self) -> None:
        emb = _mocked(lambda _request: self.fail("should not POST"))
        self.assertEqual(emb.embed_passages([]), [])


class TestRemoteEmbedderAuth(unittest.TestCase):
    """En-tête Bearer sur les requêtes d'embeddings distantes (serveur protégé par JWT)."""

    def test_init_sets_header_when_key_given(self) -> None:
        emb = RemoteEmbedder("http://mock.local/v1", api_key="jwt-tok")
        self.assertEqual(emb._client.headers.get("Authorization"), "Bearer jwt-tok")

    def test_init_no_header_without_key(self) -> None:
        emb = RemoteEmbedder("http://mock.local/v1")
        self.assertIsNone(emb._client.headers.get("Authorization"))

    def test_post_carries_header_end_to_end(self) -> None:
        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["auth"] = request.headers.get("Authorization")
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5, 0.25]}]})

        emb = RemoteEmbedder("http://mock.local/v1", api_key="jwt-tok")
        # Remplace le transport mocké en conservant les en-têtes posés par __init__.
        emb._client = httpx.Client(
            transport=httpx.MockTransport(handler), headers=emb._client.headers
        )
        emb.embed_query("q")
        self.assertEqual(seen["auth"], "Bearer jwt-tok")


class TestMakeEmbedder(unittest.TestCase):
    def test_returns_remote_when_url_set(self) -> None:
        emb = make_embedder("jinaai/jina-embeddings-v2-base-code", Path("/tmp/x"), "http://h/v1")
        self.assertIsInstance(emb, RemoteEmbedder)
        # Le modèle configuré est propagé au payload (Ollama exige le tag réel ;
        # llama.cpp ignore ce champ).
        self.assertEqual(emb.model, "jinaai/jina-embeddings-v2-base-code")

    def test_api_key_set_bearer_header(self) -> None:
        emb = make_embedder(
            "jinaai/jina-embeddings-v2-base-code", Path("/tmp/x"), "http://h/v1", api_key="tok"
        )
        assert isinstance(emb, RemoteEmbedder)
        self.assertEqual(emb._client.headers.get("Authorization"), "Bearer tok")

    def test_returns_local_fastembed_by_default(self) -> None:
        # Embedder is lazy: construction must not download or load any model.
        # Détection auto désactivée : on teste ici le repli CPU pur (P1-4 est
        # couvert par tests/test_gpu_autodetect.py).
        with no_gpu_autodetect(), tempfile.TemporaryDirectory() as td:
            emb = make_embedder("jinaai/jina-embeddings-v2-base-code", Path(td))
        self.assertIsInstance(emb, Embedder)
        self.assertEqual(emb.model_name, "jinaai/jina-embeddings-v2-base-code")


class TestEffectiveEmbeddingModel(unittest.TestCase):
    def test_local_identity_is_model_name(self) -> None:
        with no_gpu_autodetect():
            s = Settings()
            self.assertEqual(effective_embedding_model(s), s.embedding_model)

    def test_remote_identity_is_url_and_overrides_model(self) -> None:
        s = Settings(embedding_url="http://h/v1/")
        self.assertEqual(effective_embedding_model(s), "remote:http://h/v1")
        # Same model name, different server -> different identity: the indexer
        # guard must see the change and force a full rebuild.
        other = Settings(embedding_url="http://h:9091/v1")
        self.assertNotEqual(effective_embedding_model(s), effective_embedding_model(other))

    def test_remote_and_local_identities_differ_even_at_same_dim(self) -> None:
        # jina (CPU) and nomic (GPU) are both 768-dim: dimension alone cannot
        # detect the switch, the identity must encode the backend.
        with no_gpu_autodetect():
            local = Settings(
                embedding_model="jinaai/jina-embeddings-v2-base-code", embedding_dim=768
            )
            remote = Settings(
                embedding_model="jinaai/jina-embeddings-v2-base-code",
                embedding_dim=768,
                embedding_url="http://gpu:8090/v1",
            )
            self.assertNotEqual(
                effective_embedding_model(local), effective_embedding_model(remote)
            )


if __name__ == "__main__":
    unittest.main()
