"""Tests P1-7 / E2 : sidecar GPU d'embeddings lancé automatiquement.

Aucun runtime n'est invoqué (docker, podman ou binaire natif ``llama-server``
bouchonnés via un faux runner/Popen qui enregistre les appels), la sonde HTTP
via ``probe_embedding_server`` et le cache modèle via un répertoire
temporaire. Ces tests vérifient que le lancement n'a lieu que dans les
conditions voulues, que le repli docker → podman → natif suit l'ordre E2, et
qu'aucune exception n'est jamais propagée (repli CPU garanti).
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
    GPU_EMBEDDING_IMAGE_CUDA,
    GPU_EMBEDDING_MODEL_FILE,
    ensure_gpu_sidecar,
    reset_sidecar_cache,
    sidecar_image,
    sidecar_mode,
    sidecar_runtime,
)
from iacorrect.hardware import HardwareInfo


class _FakeRunner:
    """Faux ``subprocess.run`` : enregistre les appels, rc pilotables."""

    def __init__(self, *, image_ok: bool = True, run_rc: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.image_ok = image_ok
        self.run_rc = run_rc

    def __call__(self, args, **_kwargs):
        args = list(args)
        self.calls.append(args)
        if len(args) >= 2 and args[0] in {"docker", "podman"}:
            if args[1] == "run":
                return subprocess.CompletedProcess(args, self.run_rc, "containerid\n", "")
            if args[1] == "image":
                rc = 0 if self.image_ok else 1
                return subprocess.CompletedProcess(args, rc, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")  # version / rm -f / curl

    def run_call(self, runtime: str = "docker") -> list[str]:
        for call in self.calls:
            if call[:2] == [runtime, "run"]:
                return call
        raise AssertionError(f"{runtime} run non appelé")


class _FakePopen:
    """Faux ``subprocess.Popen`` : enregistre les appels (mode natif E2)."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        return object()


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
        # GPU-1 : matériel de test figé (Vulkan) — les tests ne dépendent
        # jamais du GPU réel de la machine hôte.
        hw = patch(
            "iacorrect.gpu_sidecar.detect_hardware",
            return_value=HardwareInfo(gpu_name="GPU de test", backend="vulkan"),
        )
        hw.start()
        self.addCleanup(hw.stop)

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

    def test_no_runtime_returns_none(self) -> None:
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
            patch("iacorrect.gpu_sidecar._native_server_bin", return_value=None),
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

    # --- E2 : repli podman puis natif ---

    def test_podman_fallback_launches_container(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
                patch("iacorrect.gpu_sidecar._podman_available", return_value=True),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                self.assertEqual(ensure_gpu_sidecar(timeout=5), DEFAULT_GPU_EMBEDDING_URL)
            run = runner.run_call("podman")
            self.assertIn("-d", run)
            self.assertIn(GPU_EMBEDDING_IMAGE, run)
            self.assertIn("--embeddings", run)
            # rm -f (idempotence) via podman précède le run
            rm_idx = next(i for i, c in enumerate(runner.calls) if c[:2] == ["podman", "rm"])
            run_idx = next(i for i, c in enumerate(runner.calls) if c[:2] == ["podman", "run"])
            self.assertLess(rm_idx, run_idx)
            # Aucune invocation docker.
            self.assertFalse(any(c and c[0] == "docker" for c in runner.calls))

    def test_native_launches_llama_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / GPU_EMBEDDING_MODEL_FILE
            model.write_bytes(b"gguf")
            popen = _FakePopen()
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
                patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
                patch("iacorrect.gpu_sidecar._native_server_bin", return_value="/usr/bin/llama-server"),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.Popen", popen),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                self.assertEqual(ensure_gpu_sidecar(timeout=5), DEFAULT_GPU_EMBEDDING_URL)
            self.assertEqual(len(popen.calls), 1)
            args, kwargs = popen.calls[0]
            self.assertEqual(args[0], "llama-server")
            self.assertIn(str(model), args)
            self.assertIn("--embeddings", args)
            host_idx = args.index("--host")
            self.assertEqual(args[host_idx + 1], "127.0.0.1")  # natif : localhost uniquement
            self.assertTrue(kwargs.get("start_new_session"))  # détaché du CLI
            # Aucun conteneur lancé.
            self.assertEqual(runner.calls, [])

    def test_native_timeout_returns_none_with_log_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            with (
                patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
                patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
                patch("iacorrect.gpu_sidecar._native_server_bin", return_value="/usr/bin/llama-server"),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.Popen", _FakePopen()),
                patch("iacorrect.gpu_sidecar.time.sleep"),
                self.assertLogs("iacorrect.gpu_sidecar", level="WARNING") as logs,
            ):
                self.assertIsNone(ensure_gpu_sidecar(timeout=0.01))
            self.assertTrue(any("sidecar.log" in line for line in logs.output))

    def test_forced_runtime_unavailable_returns_none(self) -> None:
        os.environ["IACORRECT_GPU_SIDECAR_RUNTIME"] = "podman"
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
        ):
            # Runtime forcé indisponible : pas de repli silencieux vers docker.
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertFalse(any(c and c[0] == "docker" for c in runner.calls))

    # --- GPU-1 : détection matérielle ---

    def test_no_gpu_detected_skips_sidecar_with_explicit_log(self) -> None:
        # Aucun GPU → pas de conteneur inutile : log explicite, repli CPU.
        runner = _FakeRunner()
        with (
            patch("iacorrect.gpu_sidecar.probe_embedding_server", _fake_probe([False])),
            patch(
                "iacorrect.gpu_sidecar.detect_hardware",
                return_value=HardwareInfo(gpu_name=None, backend="none"),
            ),
            patch("iacorrect.gpu_sidecar.subprocess.run", runner),
            self.assertLogs("iacorrect.gpu_sidecar", level="INFO") as logs,
        ):
            self.assertIsNone(ensure_gpu_sidecar())
        self.assertEqual(runner.calls, [])  # aucun subprocess du tout
        self.assertTrue(any("CPU fastembed" in line for line in logs.output))

    def test_cuda_backend_selects_cuda_image_and_gpus_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / GPU_EMBEDDING_MODEL_FILE).write_bytes(b"gguf")
            runner = _FakeRunner()
            with (
                patch(
                    "iacorrect.gpu_sidecar.probe_embedding_server",
                    _fake_probe([False, False, False, True]),
                ),
                patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
                patch(
                    "iacorrect.gpu_sidecar.detect_hardware",
                    return_value=HardwareInfo(gpu_name="NVIDIA RTX 3060", backend="cuda"),
                ),
                patch("iacorrect.gpu_sidecar.GPU_EMBEDDING_MODELS_DIR", Path(tmp)),
                patch("iacorrect.gpu_sidecar.subprocess.run", runner),
                patch("iacorrect.gpu_sidecar.time.sleep"),
            ):
                self.assertEqual(ensure_gpu_sidecar(timeout=5), DEFAULT_GPU_EMBEDDING_URL)
            run = runner.run_call()
            self.assertIn(GPU_EMBEDDING_IMAGE_CUDA, run)
            self.assertNotIn(GPU_EMBEDDING_IMAGE, run)
            # NVIDIA : --gpus all (Container Toolkit), pas de nœud DRM.
            self.assertEqual(run[run.index("--gpus") + 1], "all")
            self.assertNotIn("--device", run)

    def test_sidecar_image_prefers_env_override(self) -> None:
        with patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR_IMAGE": "mon-image:v1"}, clear=True):
            self.assertEqual(sidecar_image(), "mon-image:v1")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "iacorrect.gpu_sidecar.detect_hardware",
                return_value=HardwareInfo(gpu_name="NVIDIA RTX 3060", backend="cuda"),
            ),
        ):
            self.assertEqual(sidecar_image(), GPU_EMBEDDING_IMAGE_CUDA)
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "iacorrect.gpu_sidecar.detect_hardware",
                return_value=HardwareInfo(gpu_name="AMD", backend="vulkan"),
            ),
        ):
            self.assertEqual(sidecar_image(), GPU_EMBEDDING_IMAGE)


class TestSidecarRuntime(unittest.TestCase):
    """E2 : résolution docker → podman → natif, mémoïsée."""

    def setUp(self) -> None:
        reset_sidecar_cache()
        self.addCleanup(reset_sidecar_cache)

    def test_off_means_no_runtime(self) -> None:
        with patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR": "off"}, clear=True):
            runner = _FakeRunner()
            with patch("iacorrect.gpu_sidecar.subprocess.run", runner):
                self.assertIsNone(sidecar_runtime())
            self.assertEqual(runner.calls, [])  # aucune détection subprocess

    def test_prefers_docker_then_podman_then_native(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=True),
            patch("iacorrect.gpu_sidecar._native_server_bin", return_value="/usr/bin/llama-server"),
        ):
            self.assertEqual(sidecar_runtime(), "docker")
        reset_sidecar_cache()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=True),
        ):
            self.assertEqual(sidecar_runtime(), "podman")
        reset_sidecar_cache()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
            patch("iacorrect.gpu_sidecar._native_server_bin", return_value="/usr/bin/llama-server"),
        ):
            self.assertEqual(sidecar_runtime(), "native")
        reset_sidecar_cache()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=False),
            patch("iacorrect.gpu_sidecar._podman_available", return_value=False),
            patch("iacorrect.gpu_sidecar._native_server_bin", return_value=None),
        ):
            self.assertIsNone(sidecar_runtime())

    def test_runtime_env_forces_and_unknown_falls_back(self) -> None:
        with (
            patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR_RUNTIME": "native"}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
            patch("iacorrect.gpu_sidecar._native_server_bin", return_value="/usr/bin/llama-server"),
        ):
            self.assertEqual(sidecar_runtime(), "native")
        reset_sidecar_cache()
        with (
            patch.dict(os.environ, {"IACORRECT_GPU_SIDECAR_RUNTIME": "rktio"}, clear=True),
            patch("iacorrect.gpu_sidecar.docker_available", return_value=True),
        ):
            # Valeur inconnue : avertissement puis détection auto.
            self.assertEqual(sidecar_runtime(), "docker")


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
