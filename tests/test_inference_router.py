"""P3-8 : façade ``InferenceRouter`` — résolution unifiée URL → serveur → device → modèle.

Verrouille :

- les trois routes (LLM principal, LLM résumés, embeddings) et la chaîne
  device « config explicite > détection auto GPU > CPU fastembed » ;
- la parité ``InferenceRouter.backend_status`` / ``support._embeddings_backend_status``
  (délégation P3-8, chaînes inchangées — zéro rupture) ;
- le mapping des profils ``[profiles.<nom>]`` (``apply_profile_values`` et la
  délégation de ``support._apply_profile``) ;
- le no-op / lancement du sidecar (``ensure_sidecar``) ;
- l'unification de la cible auto GPU (``auto_gpu_target_url`` partagée entre
  la détection P1-4 et le sidecar P1-7, qui délègue via ``_target_url``).
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

from hermeticity import HermeticEmbeddingsMixin

from iacorrect.config import Settings
from iacorrect.embeddings import DEFAULT_GPU_EMBEDDING_URL, auto_gpu_target_url
from iacorrect.inference import (
    PROFILE_KEYS,
    InferenceRouter,
    apply_profile_values,
)


def _settings(**overrides: object) -> Settings:
    base: dict = {
        "repo_dir": Path("/tmp/x"),
        "db_path": Path("/tmp/x/index.db"),
        "cache_dir": Path("/tmp/x/cache"),
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


class TestInferenceRoutes(HermeticEmbeddingsMixin, unittest.TestCase):
    """Routes LLM / résumés / embeddings et chaîne device."""

    def test_llm_route(self) -> None:
        s = _settings(llm_base_url="http://h1:1/v1", llm_model="m-llm")
        route = InferenceRouter(s).llm()
        self.assertEqual(route.role, "llm")
        self.assertEqual(route.url, "http://h1:1/v1")
        self.assertEqual(route.model, "m-llm")
        self.assertEqual(route.device, "remote")
        self.assertIsNone(route.identity)

    def test_summary_route(self) -> None:
        s = _settings(
            summary_llm_base_url="http://h2:2/v1", summary_llm_model="m-sum"
        )
        route = InferenceRouter(s).summary_llm()
        self.assertEqual(route.role, "summary_llm")
        self.assertEqual(route.url, "http://h2:2/v1")
        self.assertEqual(route.model, "m-sum")
        self.assertEqual(route.device, "remote")

    def test_embeddings_route_explicit_url(self) -> None:
        s = _settings(embedding_url="http://emb:2/v1", embedding_model="m-emb")
        route = InferenceRouter(s).embeddings()
        self.assertEqual(route.role, "embeddings")
        self.assertEqual(route.device, "remote")
        self.assertEqual(route.url, "http://emb:2/v1")
        # Identité P0-2 : le serveur définit l'espace vectoriel.
        self.assertEqual(route.identity, "remote:http://emb:2/v1")

    def test_embeddings_route_gpu_auto_detected(self) -> None:
        s = _settings(embedding_model="m-emb")
        with mock.patch(
            "iacorrect.embeddings.detect_gpu_embedding_url",
            return_value="http://gpu:3/v1",
        ):
            route = InferenceRouter(s).embeddings()
        self.assertEqual(route.device, "gpu")
        self.assertEqual(route.url, "http://gpu:3/v1")
        self.assertEqual(route.identity, "remote:http://gpu:3/v1")

    def test_embeddings_route_cpu_fallback(self) -> None:
        s = _settings(embedding_model="m-emb")  # hermetic : pas de détection
        route = InferenceRouter(s).embeddings()
        self.assertEqual(route.device, "cpu")
        self.assertIsNone(route.url)
        self.assertEqual(route.model, "m-emb")
        self.assertEqual(route.identity, "m-emb")

    def test_gpu_detected_url_exposed(self) -> None:
        s = _settings()
        with mock.patch(
            "iacorrect.embeddings.detect_gpu_embedding_url",
            return_value="http://gpu:3/v1",
        ):
            self.assertEqual(InferenceRouter(s).gpu_detected_url(), "http://gpu:3/v1")


class TestBackendStatus(HermeticEmbeddingsMixin, unittest.TestCase):
    """``backend_status`` : mêmes chaînes que l'ancien helper CLI (zéro rupture)."""

    def test_backend_status_exact_strings(self) -> None:
        router = InferenceRouter(_settings(embedding_url="http://emb:2/v1"))
        self.assertEqual(
            router.backend_status(), "serveur configuré : http://emb:2/v1"
        )
        router = InferenceRouter(_settings(embedding_model="m-emb"))
        self.assertEqual(router.backend_status(), "CPU fastembed : m-emb")
        with mock.patch(
            "iacorrect.embeddings.detect_gpu_embedding_url",
            return_value="http://gpu:3/v1",
        ):
            router = InferenceRouter(_settings(embedding_model="m-emb"))
            self.assertEqual(
                router.backend_status(),
                "serveur GPU (détection auto) : http://gpu:3/v1",
            )

    def test_backend_status_matches_support_delegation(self) -> None:
        from iacorrect.cli.support import _embeddings_backend_status

        cases = [
            _settings(embedding_url="http://emb:2/v1"),
            _settings(embedding_model="m-emb"),
        ]
        for s in cases:
            self.assertEqual(
                InferenceRouter(s).backend_status(), _embeddings_backend_status(s)
            )
        with mock.patch(
            "iacorrect.embeddings.detect_gpu_embedding_url",
            return_value="http://gpu:3/v1",
        ):
            s = _settings(embedding_model="m-emb")
            self.assertEqual(
                InferenceRouter(s).backend_status(), _embeddings_backend_status(s)
            )


class TestApplyProfileValues(HermeticEmbeddingsMixin, unittest.TestCase):
    """Mapping canonique des clés ``[profiles.<nom>]`` vers ``Settings``."""

    def test_profile_keys_set(self) -> None:
        self.assertEqual(
            set(PROFILE_KEYS),
            {"url", "model", "embedding", "embedding_url", "summary_url", "summary_model",
             "api_key", "summary_api_key", "embedding_api_key"},
        )

    def test_url_sets_llm_and_summary(self) -> None:
        s = _settings()
        apply_profile_values(s, {"url": "http://p:1/v1"})
        self.assertEqual(s.llm_base_url, "http://p:1/v1")
        self.assertEqual(s.summary_llm_base_url, "http://p:1/v1")

    def test_explicit_summary_url_wins(self) -> None:
        s = _settings()
        apply_profile_values(s, {"url": "http://p:1/v1", "summary_url": "http://p:2/v1"})
        self.assertEqual(s.llm_base_url, "http://p:1/v1")
        self.assertEqual(s.summary_llm_base_url, "http://p:2/v1")

    def test_full_mapping(self) -> None:
        s = _settings()
        apply_profile_values(
            s,
            {
                "url": "http://p:1/v1",
                "model": "m-llm",
                "embedding": "m-emb",
                "embedding_url": "http://emb:2/v1",
                "summary_model": "m-sum",
            },
        )
        self.assertEqual(s.llm_model, "m-llm")
        self.assertEqual(s.embedding_model, "m-emb")
        self.assertEqual(s.embedding_url, "http://emb:2/v1")
        self.assertEqual(s.summary_llm_model, "m-sum")

    def test_support_apply_profile_delegates_same_mapping(self) -> None:
        """``support._apply_profile`` (recherche + erreur CLI) délègue le mapping."""
        from iacorrect.cli.support import _apply_profile

        s = _settings()
        ws = mock.Mock()
        ws.profiles = {"gpu": {"url": "http://p:1/v1", "embedding": "m-emb"}}
        _apply_profile(s, ws, "gpu")
        self.assertEqual(s.llm_base_url, "http://p:1/v1")
        self.assertEqual(s.summary_llm_base_url, "http://p:1/v1")
        self.assertEqual(s.embedding_model, "m-emb")

    def test_router_consumes_profile_values(self) -> None:
        """Le routeur voit les valeurs posées par le profil (URL-3 + P3-8)."""
        s = _settings()
        apply_profile_values(s, {"url": "http://p:1/v1", "embedding_url": "http://emb:2/v1"})
        router = InferenceRouter(s)
        self.assertEqual(router.llm().url, "http://p:1/v1")
        self.assertEqual(router.summary_llm().url, "http://p:1/v1")
        route = router.embeddings()
        self.assertEqual(route.device, "remote")
        self.assertEqual(route.identity, "remote:http://emb:2/v1")


class TestEnsureSidecar(HermeticEmbeddingsMixin, unittest.TestCase):
    """``ensure_sidecar`` : no-op avec URL explicite, lancement sinon, jamais bloquant."""

    def test_noop_with_explicit_url(self) -> None:
        s = _settings(embedding_url="http://emb:2/v1")
        with mock.patch("iacorrect.gpu_sidecar.ensure_gpu_sidecar") as ensure:
            InferenceRouter(s).ensure_sidecar()
        ensure.assert_not_called()

    def test_launches_when_no_explicit_url(self) -> None:
        s = _settings()
        with mock.patch("iacorrect.gpu_sidecar.ensure_gpu_sidecar") as ensure:
            InferenceRouter(s).ensure_sidecar()
        ensure.assert_called_once_with()

    def test_failure_is_swallowed(self) -> None:
        s = _settings()
        with mock.patch(
            "iacorrect.gpu_sidecar.ensure_gpu_sidecar",
            side_effect=RuntimeError("boom"),
        ):
            InferenceRouter(s).ensure_sidecar()  # ne doit pas lever


class TestAutoTargetUnification(HermeticEmbeddingsMixin, unittest.TestCase):
    """Cible auto GPU : source de vérité unique partagée détection / sidecar."""

    def test_default_target(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("IACORRECT_EMBEDDING_AUTO_URL", None)
            self.assertEqual(auto_gpu_target_url(), DEFAULT_GPU_EMBEDDING_URL)

    def test_env_override_and_empty_disables(self) -> None:
        with mock.patch.dict(
            os.environ, {"IACORRECT_EMBEDDING_AUTO_URL": "http://gpu-lan:9999/v1"}
        ):
            self.assertEqual(auto_gpu_target_url(), "http://gpu-lan:9999/v1")
        with mock.patch.dict(os.environ, {"IACORRECT_EMBEDDING_AUTO_URL": ""}):
            self.assertIsNone(auto_gpu_target_url())

    def test_sidecar_target_url_delegates(self) -> None:
        from iacorrect import gpu_sidecar

        with mock.patch.dict(
            os.environ, {"IACORRECT_EMBEDDING_AUTO_URL": "http://gpu-lan:9999/v1"}
        ):
            self.assertEqual(gpu_sidecar._target_url(), "http://gpu-lan:9999/v1")
        with mock.patch.dict(os.environ, {"IACORRECT_EMBEDDING_AUTO_URL": ""}):
            self.assertIsNone(gpu_sidecar._target_url())


if __name__ == "__main__":
    unittest.main()