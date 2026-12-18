"""Tests P1-7 : sidecar GPU d'embeddings lancé automatiquement.

Aucun Docker n'est invoqué : la CLI ``docker`` est bouchonnée via un faux
runner qui enregistre les appels, la sonde HTTP via ``probe_embedding_server``
et le cache modèle via un répertoire temporaire. Ces tests vérifient que le
lancement n'a lieu que dans les conditions voulues et qu'aucune exception
n'est jamais propagée (repli CPU garanti).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hermeticity import HermeticEmbeddingsMixin, no_gpu_autodetect

from iacorrect.embeddings import DEFAULT_GPU_EMBEDDING_URL
from iacorrect.gpu_sidecar import (
    GPU_EMBEDDING_CONTAINER,
    GPU_EMBEDDING_IMAGE,
    GPU_EMBEDDING_MODEL_FILE,
    ensure_gpu_sidecar,
    reset_sidecar_cache,
    sidecar_mode,
)


class _FakeRunner:
    """Faux ``subprocess.run`` : enregistre les appels, rc pilotables."""

    def __init__(self, *, image_ok: bool = True, run_rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.image_ok = image_ok
        self.run_rc = run_rc

    def __call__(self, args, **_kwargs):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(args, self.run_rc, "containerid\n", "")
        if args[:2] == ["docker", "image"]:
            rc = 0 if self.image_ok else 1
            return subprocess.CompletedProcess(args, rc, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")  # version / rm -f / curl

    def run_call(self) -> list[str]:
        for call in self.calls:
            if call[:2] == ["docker", "run"]:
                return call
        raise AssertionError("docker run non appelé")


def _fake_probe(results: list[bool]):
    """Sonde factice : consomme ``results``, répète la dernière valeur."""

    def probe(url: str, timeout: float = 2.0) -> bool:
        return results.pop(0) if len(results) > 1 else results[0]

    return probe


class TestEnsureGpuSidecar(unittest.TestCase):
    """Isolation : env neutralisé, cache Docker vidé, aucun appel réel."""

    def setUp(self) -> None:
        reset_sidecar_cache()
        self.addCleanup(reset_sidecar_cache)
        patcher = patch.dict(
            os.environ,
            {"IACORRECT_GPU_SIDECAR": "auto"},
            clear=True,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    # --- garde-fous : jamais de lancement hors conditions ---

    def test_mode_off_returns_none(self) -> None:
        os.environ["IACORRECT_GPU_SIDECAR"] = "off"
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
        ):
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertEqual(runner.calls, [])  # aucun subprocess du tout

    def test_empty_auto_url_disables_sidecar(self) -> None:
        # Chaîne vide = détection auto désactivée (P1-4) → pas de sidecar.
        os.environ["IACORRECT_EMBEDDING_AUTO_URL"] = ""
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
        ):
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertEqual(runner.calls, [])

    def test_existing_server_short_circuits(self) -> None:
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([True])),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
        ):
            self.assertEqual(ensure_gpu_sidecar(), DEFAULT_GPU_EMBEDDING_URL)
        self.assertEqual(runner.calls, [])  # serveur déjà là : aucun docker

    def test_no_docker_returns_none(self) -> None:
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
        ):
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertEqual(runner.calls, [])

    def test_missing_image_returns_none_with_warning(self) -> None:
        runner = _FakeRunner(image_ok=False)
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
            self.assertLogs("iacorrect.gpu_sidecar", level="WARNING") as logs,
        ):
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertNotIn("run", [c[1] for c in runner.calls if len(c) > 1])
        self.assertTrue(any(GPU_EMBEDDING_IMAGE in line for line in logs.output))

    def test_model_missing_without_curl_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runner = _FakeRunner()
            with (
                patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch(
                    "iacorrect.gpu_sidecar.shutil.which",
                    side_effect=lambda name: "/usr/bin/docker" if name == "docker" else None,
                ),
                self.assertLogs("iacorrect.gpu_sidecar", level="WARNING") as logs,
            ):
                self.assertIsNone(ensure_gpu_sidecar())
            # Seule l'inspection d'image a lieu : ni rm, ni run, ni curl.
            self.assertEqual([c[1] for c in runner.calls if len(c) > 1], ["image"])
            self.assertTrue(any("curl" in line for line in logs.output))

    # --- chemin nominal ---

    def test_happy_path_launches_container(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / GPU_EMBEDDING_MODEL_FILE
            model.write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, False, False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                self.assertEqual(ensure_gpu_sidecar(timeout=5), DEFAULT_GPU_EMBEDDING_URL)
            run = runner.run_call()
            self.assertIn("-d", run)
            self.assertIn(GPU_EMBEDDING_CONTAINER, run)
            self.assertIn(GPU_EMBEDDING_IMAGE, run)
            self.assertIn("--embeddings", run)
            self.assertIn("8090:8080", run)
            self.assertIn(f"/models/{GPU_EMBEDDING_MODEL_FILE}", run)
            # rm -f (idempotence) précède le run
            rm_idx = next(i for i, c in enumerate(runner.calls) if c[:2] == ["docker", "rm"])
            run_idx = next(i for i, c in enumerate(runner.calls) if c[:2] == ["docker", "run"])
            self.assertLess(rm_idx, run_idx)

    def test_custom_auto_url_maps_its_port(self) -> None:
        os.environ["IACORRECT_EMBEDDING_AUTO_URL"] = "http://localhost:9100/v1"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                self.assertEqual(ensure_gpu_sidecar(timeout=5), "http://localhost:9100/v1")
            self.assertIn("9100:8080", runner.run_call())

    def test_custom_image_env_is_used(self) -> None:
        os.environ["IACORRECT_GPU_SIDECAR_IMAGE"] = "mon-image:v1"
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                ensure_gpu_sidecar(timeout=5)
            run = runner.run_call()
            self.assertIn("mon-image:v1", run)
            self.assertNotIn(GPU_EMBEDDING_IMAGE, run)

    def test_run_failure_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner(run_rc=1)
            with (
                patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
            ):
                self.assertIsNone(ensure_gpu_sidecar(timeout=5))

    def test_timeout_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
                self.assertLogs("iacorrect.gpu_sidecar", level="WARNING") as logs,
            ):
                self.assertIsNone(ensure_gpu_sidecar(timeout=0.01))
            self.assertTrue(any("docker logs" in line for line in logs.output))


class TestSidecarMode(unittest.TestCase):
    def test_mode_defaults_to_auto(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(sidecar_mode(), "auto")

    def test_mode_off(self) -> None:
        with patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR": " OFF "}):
            self.assertEqual(sidecar_mode(), "off")


class TestHermeticityCoversSidecar(HermeticEmbeddingsMixin, unittest.TestCase):
    """Le mixin d'hermeticité doit désactiver le sidecar (P1-7)."""

    def test_mixin_disables_sidecar(self) -> None:
        self.assertEqual(os.environ.get("IACORRECT_GPU_SIDECAR"), "off")

    def test_no_gpu_autodetect_context_disables_sidecar(self) -> None:
        with no_gpu_autodetect():
            self.assertEqual(os.environ.get("IACORRECT_GPU_SIDECAR"), "off")


if __name__ == "__main__":
    unittest.main()
