"""Tests P1-4 : détection automatique du serveur d'embeddings GPU.

La détection sonde ``http://localhost:8090/v1/models`` (surchargeable via
``IACORRECT_EMBEDDING_AUTO_URL``). Ces tests bouchonnent toujours la sonde
HTTP : aucun appel réseau réel, quel que soit l'état du conteneur
``iacorrect-embed-gpu`` sur la machine.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from hermeticity import no_gpu_autodetect

from iacorrect.config import Settings, effective_embedding_model
from iacorrect.embeddings import (
    DEFAULT_GPU_EMBEDDING_URL,
    Embedder,
    RemoteEmbedder,
    detect_gpu_embedding_url,
    make_embedder,
    reset_gpu_detection_cache,
    resolve_embedding_url,
)


class _DetectionTestCase(unittest.TestCase):
    """Isolation : cache mémoïsé vidé avant/après, EMBEDDING_URL neutralisé."""

    def setUp(self) -> None:
        reset_gpu_detection_cache()
        self.addCleanup(reset_gpu_detection_cache)
        # clear=True : ces tests exercent la détection avec des sondes
        # bouchonnées ; IACORRECT_EMBEDDING_AUTO_URL hérité de l'environnement
        # (ou du shell) ne doit jamais la désactiver en coulisses.
        env = patch.dict(os.environ, {"EMBEDDING_URL": ""}, clear=True)
        env.start()
        self.addCleanup(env.stop)


class TestDetectGpuEmbeddingUrl(_DetectionTestCase):
    def test_detects_default_url_when_server_answers(self) -> None:
        calls: list[str] = []

        def handler(url: str, **_kwargs) -> httpx.Response:
            calls.append(url)
            return httpx.Response(200)

        with patch("iacorrect.embeddings.httpx.get", handler):
            self.assertEqual(detect_gpu_embedding_url(), DEFAULT_GPU_EMBEDDING_URL)
        self.assertEqual(calls, [DEFAULT_GPU_EMBEDDING_URL + "/models"])

    def test_no_detection_when_server_unreachable(self) -> None:
        def handler(_url: str, **_kwargs) -> httpx.Response:
            raise httpx.ConnectError("refused")

        with patch("iacorrect.embeddings.httpx.get", handler):
            self.assertIsNone(detect_gpu_embedding_url())

    def test_non_200_response_is_not_detected(self) -> None:
        with patch(
            "iacorrect.embeddings.httpx.get",
            lambda _url, **_kw: httpx.Response(503),
        ):
            self.assertIsNone(detect_gpu_embedding_url())

    def test_detection_is_memoized_per_process(self) -> None:
        calls: list[str] = []

        def handler(url: str, **_kwargs) -> httpx.Response:
            calls.append(url)
            return httpx.Response(200)

        with patch("iacorrect.embeddings.httpx.get", handler):
            detect_gpu_embedding_url()
            detect_gpu_embedding_url()
            detect_gpu_embedding_url()
        self.assertEqual(len(calls), 1, "la sonde ne doit être effectuée qu'une fois")

    def test_env_override_changes_probe_target(self) -> None:
        calls: list[str] = []

        def handler(url: str, **_kwargs) -> httpx.Response:
            calls.append(url)
            return httpx.Response(200)

        env = {"IACORRECT_EMBEDDING_AUTO_URL": "http://gpu-lan:9999/v1"}
        with patch.dict(os.environ, env), patch("iacorrect.embeddings.httpx.get", handler):
            self.assertEqual(detect_gpu_embedding_url(), "http://gpu-lan:9999/v1")
        self.assertEqual(calls, ["http://gpu-lan:9999/v1/models"])

    def test_empty_env_disables_detection_without_probing(self) -> None:
        def handler(_url: str, **_kwargs) -> httpx.Response:
            self.fail("la sonde ne doit pas être émise quand la détection est désactivée")

        env = {"IACORRECT_EMBEDDING_AUTO_URL": ""}
        with patch.dict(os.environ, env), patch("iacorrect.embeddings.httpx.get", handler):
            self.assertIsNone(detect_gpu_embedding_url())


class TestResolveEmbeddingUrl(_DetectionTestCase):
    def test_explicit_url_wins_without_probing(self) -> None:
        def handler(_url: str, **_kwargs) -> httpx.Response:
            self.fail("URL explicite : aucune détection ne doit être sondée")

        with patch("iacorrect.embeddings.httpx.get", handler):
            self.assertEqual(resolve_embedding_url("http://explicit/v1"), "http://explicit/v1")

    def test_falls_back_to_detection(self) -> None:
        with patch(
            "iacorrect.embeddings.detect_gpu_embedding_url", return_value="http://detected/v1"
        ):
            self.assertEqual(resolve_embedding_url(None), "http://detected/v1")


class TestBackendSelection(_DetectionTestCase):
    def test_make_embedder_uses_detected_server(self) -> None:
        with (
            tempfile.TemporaryDirectory() as td,
            patch(
                "iacorrect.embeddings.httpx.get",
                lambda _url, **_kw: httpx.Response(200),
            ),
        ):
            emb = make_embedder("some-model", Path(td))
        self.assertIsInstance(emb, RemoteEmbedder)
        self.assertEqual(emb.model_name, f"remote:{DEFAULT_GPU_EMBEDDING_URL}")

    def test_make_embedder_falls_back_to_cpu(self) -> None:
        with no_gpu_autodetect(), tempfile.TemporaryDirectory() as td:
            emb = make_embedder("some-model", Path(td))
        self.assertIsInstance(emb, Embedder)


class TestEffectiveIdentity(_DetectionTestCase):
    def test_identity_reflects_detected_server(self) -> None:
        # Les gardes P0-2 comparent l'identité : make_embedder et
        # effective_embedding_model doivent résoudre le même serveur.
        with patch(
            "iacorrect.embeddings.httpx.get",
            lambda _url, **_kw: httpx.Response(200),
        ):
            identity = effective_embedding_model(Settings())
        self.assertEqual(identity, f"remote:{DEFAULT_GPU_EMBEDDING_URL}")

    def test_explicit_url_identity_unchanged(self) -> None:
        with no_gpu_autodetect():
            settings = Settings(embedding_url="http://explicit/v1")
            self.assertEqual(effective_embedding_model(settings), "remote:http://explicit/v1")


if __name__ == "__main__":
    unittest.main()
