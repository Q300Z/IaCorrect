"""Détection matérielle locale CPU/GPU (GPU-1).

Sonde unique du matériel graphique, consommée par :

- le sidecar GPU d'embeddings (:mod:`iacorrect.gpu_sidecar`) : choix de
  l'image du conteneur (``:server-cuda`` vs ``:server-vulkan``) et refus de
  lancer un conteneur inutile quand aucune carte graphique n'est détectée ;
- ``iacorrect doctor`` : ligne « GPU » du diagnostic.

Ordre de détection (:func:`detect_hardware`) :

1. variable ``IACORRECT_GPU_BACKEND`` si elle force un backend (``cuda``,
   ``vulkan``, ``none``/``cpu``) — rend la détection déterministe (tests
   hermétiques) et couvre du matériel exotique que les sondes ne voient pas ;
2. ``nvidia-smi --query-gpu=name --format=csv,noheader`` → NVIDIA (CUDA) ;
3. ``/sys/class/drm/card*/device/vendor`` : vendeur PCI ``0x1002`` (AMD)
   ou ``0x8086`` (Intel) → backend Vulkan ;
4. sinon → CPU seul (``backend="none"``).

Le résultat est mémoïsé par processus (:func:`reset_hardware_cache` le vide,
tests compris). Aucune exception n'est propagée : toute sonde en échec
tombe sur « CPU seul ».
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: Vendeurs PCI (sysfs DRM) couverts par le backend Vulkan, en attendant
#: l'ajout d'un mapping device→modèle plus fin.
_VULKAN_VENDORS: dict[str, str] = {"0x1002": "AMD", "0x8086": "Intel"}

#: Libellés lisibles des backends (rendu doctor/log).
_BACKEND_LABELS: dict[str, str] = {"cuda": "CUDA", "vulkan": "Vulkan"}

#: Racine sysfs des cartes DRM (constante module : patchable en test).
_DRM_SYSFS = Path("/sys/class/drm")


@dataclass(frozen=True)
class HardwareInfo:
    """Vue du matériel graphique local, telle que détectée par :func:`detect_hardware`."""

    #: Nom du GPU (``nvidia-smi``) ou vendeur (sysfs), None si CPU seul.
    gpu_name: str | None
    #: Backend exploitable : ``cuda``, ``vulkan`` ou ``none`` (CPU seul).
    backend: str

    @property
    def has_gpu(self) -> bool:
        """True si un GPU exploitable a été détecté (ou forcé)."""
        return self.backend != "none"

    def describe(self) -> str:
        """Description lisible pour ``doctor`` et les logs, ex. ``NVIDIA RTX 3060 (CUDA)``."""
        if self.backend == "none":
            return "aucun GPU détecté (CPU seul)"
        label = _BACKEND_LABELS.get(self.backend, self.backend.upper())
        return f"{self.gpu_name or 'GPU'} ({label})"


#: Mémoïsation par processus (voir :func:`reset_hardware_cache`).
_cache: HardwareInfo | None = None


def reset_hardware_cache() -> None:
    """Vide la mémoïsation de :func:`detect_hardware` (tests, changements matériels)."""
    global _cache
    _cache = None


def _forced_backend() -> str | None:
    """Valeur de ``IACORRECT_GPU_BACKEND`` normalisée, ou None si pas de force.

    Valeurs reconnues : ``cuda``, ``vulkan``, ``none`` (alias ``cpu``).
    Toute autre valeur non vide : avertissement puis détection auto.
    """
    forced = (os.getenv("IACORRECT_GPU_BACKEND") or "").strip().lower()
    if not forced or forced == "auto":
        return None
    if forced in {"none", "cpu"}:
        return "none"
    if forced in {"cuda", "vulkan"}:
        return forced
    logger.warning(
        "Matériel : IACORRECT_GPU_BACKEND=%r inconnu (cuda|vulkan|none) — détection auto.",
        forced,
    )
    return None


def _nvidia_gpu_name() -> str | None:
    """Nom du premier GPU NVIDIA via ``nvidia-smi``, ou None (absent/échec)."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        name = line.strip()
        if name:
            return name
    return None


def _drm_card_vendors() -> list[str]:
    """Vendeurs PCI (``0x…``) des cartes DRM lues dans sysfs, dans l'ordre."""
    vendors: list[str] = []
    try:
        cards = sorted(_DRM_SYSFS.glob("card[0-9]*"))
    except OSError:
        return vendors
    for card in cards:
        try:
            vendor = (card / "device" / "vendor").read_text().strip()
        except OSError:
            continue
        if vendor:
            vendors.append(vendor)
    return vendors


def _probe() -> HardwareInfo:
    """Sonde effective : nvidia-smi (CUDA) puis sysfs DRM (Vulkan), sinon CPU."""
    name = _nvidia_gpu_name()
    if name is not None:
        return HardwareInfo(gpu_name=name, backend="cuda")
    for vendor in _drm_card_vendors():
        if vendor in _VULKAN_VENDORS:
            return HardwareInfo(gpu_name=_VULKAN_VENDORS[vendor], backend="vulkan")
    return HardwareInfo(gpu_name=None, backend="none")


def _detect() -> HardwareInfo:
    forced = _forced_backend()
    if forced == "none":
        return HardwareInfo(gpu_name=None, backend="none")
    info = _probe()
    if forced is not None and info.backend != forced:
        # Force explicite : on fait confiance à l'utilisateur même si la
        # sonde n'a rien confirmé (matériel exotique, conteneur, WSL…).
        info = HardwareInfo(gpu_name=info.gpu_name, backend=forced)
    return info


def detect_hardware() -> HardwareInfo:
    """Sonde unique du matériel CPU/GPU, mémoïsée par processus.

    Ne lève jamais : toute anomalie de sonde retombe sur « CPU seul ».
    """
    global _cache
    if _cache is None:
        _cache = _detect()
        logger.debug("Matériel détecté : %s", _cache.describe())
    return _cache