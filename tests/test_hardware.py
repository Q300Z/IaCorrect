"""GPU-1 : détection matérielle CPU/GPU locale.

Hermeticité totale : aucun ``nvidia-smi`` réel, aucun sysfs réel — les sondes
basses niveau sont patchées (ou le sysfs simulé dans un répertoire
temporaire), et l'override ``IACORRECT_GPU_BACKEND`` est exercé directement.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from iacorrect.hardware import (
    HardwareInfo,
    _drm_card_vendors,
    _nvidia_gpu_name,
    detect_hardware,
    reset_hardware_cache,
)


def _completed(rc: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr="")


class TestLowLevelProbes(unittest.TestCase):
    """Sondes bas niveau : nvidia-smi et sysfs DRM, sans jamais les invoquer."""

    def test_nvidia_probe_parses_first_name(self) -> None:
        fake = _completed(stdout="NVIDIA RTX 3060\n")
        with patch("iacorrect.hardware.subprocess.run", return_value=fake) as run:
            self.assertEqual(_nvidia_gpu_name(), "NVIDIA RTX 3060")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], "nvidia-smi")

    def test_nvidia_probe_missing_binary_returns_none(self) -> None:
        with patch("iacorrect.hardware.subprocess.run", side_effect=OSError("ENOENT")):
            self.assertIsNone(_nvidia_gpu_name())

    def test_nvidia_probe_nonzero_exit_returns_none(self) -> None:
        with patch("iacorrect.hardware.subprocess.run", return_value=_completed(rc=1)):
            self.assertIsNone(_nvidia_gpu_name())

    def test_nvidia_probe_empty_output_returns_none(self) -> None:
        with patch("iacorrect.hardware.subprocess.run", return_value=_completed(stdout="\n\n")):
            self.assertIsNone(_nvidia_gpu_name())

    def test_drm_vendors_read_sysfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card = root / "card1"
            (card / "device").mkdir(parents=True)
            (card / "device" / "vendor").write_text("0x1002\n")
            with patch("iacorrect.hardware._DRM_SYSFS", root):
                self.assertEqual(_drm_card_vendors(), ["0x1002"])

    def test_drm_vendors_skips_unreadable_cards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "card0" / "device").mkdir(parents=True)  # pas de fichier vendor
            with patch("iacorrect.hardware._DRM_SYSFS", root):
                self.assertEqual(_drm_card_vendors(), [])

    def test_drm_vendors_missing_dir_returns_empty(self) -> None:
        with patch("iacorrect.hardware._DRM_SYSFS", Path("/nonexistent-drm-dir")):
            self.assertEqual(_drm_card_vendors(), [])


class TestDetectHardware(unittest.TestCase):
    """Ordre de détection, override env, mémoïsation — sondes patchées."""

    def setUp(self) -> None:
        reset_hardware_cache()
        self.addCleanup(reset_hardware_cache)
        patcher = patch.dict(os.environ, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _probe(self, *, nvidia: str | None, vendors: list[str]):
        """Contexte de sondes contrôlées (nvidia-smi + sysfs)."""
        return (
            patch("iacorrect.hardware._nvidia_gpu_name", return_value=nvidia),
            patch("iacorrect.hardware._drm_card_vendors", return_value=vendors),
        )

    def test_nvidia_wins_over_sysfs(self) -> None:
        nvidia, vendors = self._probe(nvidia="NVIDIA RTX 3060", vendors=["0x1002"])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "cuda")
        self.assertEqual(info.gpu_name, "NVIDIA RTX 3060")
        self.assertTrue(info.has_gpu)
        self.assertEqual(info.describe(), "NVIDIA RTX 3060 (CUDA)")

    def test_amd_sysfs_detected_as_vulkan(self) -> None:
        nvidia, vendors = self._probe(nvidia=None, vendors=["0x1002"])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "vulkan")
        self.assertEqual(info.gpu_name, "AMD")
        self.assertEqual(info.describe(), "AMD (Vulkan)")

    def test_intel_sysfs_detected_as_vulkan(self) -> None:
        nvidia, vendors = self._probe(nvidia=None, vendors=["0x8086"])
        with nvidia, vendors:
            self.assertEqual(detect_hardware().backend, "vulkan")

    def test_unknown_vendor_falls_to_cpu(self) -> None:
        nvidia, vendors = self._probe(nvidia=None, vendors=["0xdead"])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "none")
        self.assertFalse(info.has_gpu)

    def test_nothing_detected_is_cpu_only(self) -> None:
        nvidia, vendors = self._probe(nvidia=None, vendors=[])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "none")
        self.assertFalse(info.has_gpu)
        self.assertEqual(info.describe(), "aucun GPU détecté (CPU seul)")

    def test_env_forces_cuda_even_without_probe(self) -> None:
        os.environ["IACORRECT_GPU_BACKEND"] = "cuda"
        nvidia, vendors = self._probe(nvidia=None, vendors=[])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "cuda")
        self.assertTrue(info.has_gpu)

    def test_env_forces_vulkan_even_without_probe(self) -> None:
        os.environ["IACORRECT_GPU_BACKEND"] = "vulkan"
        nvidia, vendors = self._probe(nvidia=None, vendors=[])
        with nvidia, vendors:
            self.assertEqual(detect_hardware().backend, "vulkan")

    def test_env_none_overrides_detected_gpu(self) -> None:
        os.environ["IACORRECT_GPU_BACKEND"] = "none"
        nvidia, vendors = self._probe(nvidia="NVIDIA RTX 3060", vendors=["0x1002"])
        with nvidia, vendors:
            info = detect_hardware()
        self.assertEqual(info.backend, "none")
        self.assertFalse(info.has_gpu)

    def test_env_cpu_is_an_alias_for_none(self) -> None:
        os.environ["IACORRECT_GPU_BACKEND"] = "CPU"
        nvidia, vendors = self._probe(nvidia="NVIDIA RTX 3060", vendors=[])
        with nvidia, vendors:
            self.assertEqual(detect_hardware().backend, "none")

    def test_env_unknown_warns_then_autodetects(self) -> None:
        os.environ["IACORRECT_GPU_BACKEND"] = "rktio"
        nvidia, vendors = self._probe(nvidia="NVIDIA RTX 3060", vendors=[])
        with nvidia, vendors, self.assertLogs("iacorrect.hardware", level="WARNING") as logs:
            info = detect_hardware()
        self.assertEqual(info.backend, "cuda")  # détection auto, pas la force invalide
        self.assertTrue(any("IACORRECT_GPU_BACKEND" in line for line in logs.output))

    def test_result_is_memoized_until_reset(self) -> None:
        calls: list[int] = []

        def fake_name() -> str | None:
            calls.append(1)
            return "NVIDIA RTX 3060"

        vendors = patch("iacorrect.hardware._drm_card_vendors", return_value=[])
        with (
            patch("iacorrect.hardware._nvidia_gpu_name", side_effect=fake_name),
            vendors,
        ):
            first = detect_hardware()
            second = detect_hardware()
        self.assertIs(first, second)  # mémoïsé : objet identique, sonde unique
        self.assertEqual(len(calls), 1)
        reset_hardware_cache()
        with (
            patch("iacorrect.hardware._nvidia_gpu_name", side_effect=fake_name),
            vendors,
        ):
            detect_hardware()
        self.assertEqual(len(calls), 2)


class TestHardwareInfo(unittest.TestCase):
    def test_has_gpu_property(self) -> None:
        self.assertTrue(HardwareInfo(gpu_name="X", backend="cuda").has_gpu)
        self.assertTrue(HardwareInfo(gpu_name="X", backend="vulkan").has_gpu)
        self.assertFalse(HardwareInfo(gpu_name=None, backend="none").has_gpu)

    def test_describe_without_name_falls_back_to_gpu(self) -> None:
        self.assertEqual(HardwareInfo(gpu_name=None, backend="cuda").describe(), "GPU (CUDA)")


if __name__ == "__main__":
    unittest.main()