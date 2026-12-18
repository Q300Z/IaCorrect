"""P1-7 : sidecar GPU d'embeddings, lancé automatiquement via Docker.

Quand aucun serveur d'embeddings GPU n'est joignable (P1-4 a sondé sans
succès) et qu'aucune URL n'est configurée explicitement, IaCorrect peut
lancer lui-même le conteneur ``iacorrect-embed-gpu`` (llama.cpp Vulkan,
modèle ``nomic-embed-text-v1.5`` Q8_0, 768 dimensions) au lieu d'exiger
une installation manuelle.

Le conteneur est détaché (``docker run -d``) : il survit au processus CLI
et les commandes suivantes le retrouvent via la détection auto (P1-4).
Arrêt : ``docker rm -f iacorrect-embed-gpu``.

Variables d'environnement :
- ``IACORRECT_GPU_SIDECAR`` : ``off`` désactive tout lancement auto
  (défaut : ``auto`` — lancer si Docker + image + modèle sont disponibles) ;
- ``IACORRECT_GPU_SIDECAR_IMAGE`` : image Docker (défaut
  ``ghcr.io/ggml-org/llama.cpp:server-vulkan``) ;
- ``IACORRECT_GPU_SIDECAR_MODEL`` : nom du fichier GGUF dans le cache
  (défaut ``nomic-embed-text-v1.5.Q8_0.gguf``) ;
- ``IACORRECT_EMBEDDING_AUTO_URL`` : cible de la détection/lancement
  (même variable que P1-4 ; chaîne vide = désactive tout, sidecar compris).

Aucune erreur n'est propagée : en cas d'échec, :func:`ensure_gpu_sidecar`
retourne ``None`` et l'appelant retombe sur les embeddings CPU.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from iacorrect.embeddings import DEFAULT_GPU_EMBEDDING_URL, probe_embedding_server

logger = logging.getLogger(__name__)

#: Nom du conteneur Docker du sidecar (idempotent : rm -f avant run).
GPU_EMBEDDING_CONTAINER = "iacorrect-embed-gpu"
#: Image llama.cpp Vulkan (serveur embeddings), même que ``iacorrect-gpu-server``.
GPU_EMBEDDING_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-vulkan"
#: Modèle d'embeddings par défaut : nomic-embed-text-v1.5, quantification Q8_0.
GPU_EMBEDDING_MODEL_FILE = "nomic-embed-text-v1.5.Q8_0.gguf"
#: Source du modèle (téléchargé dans le cache si absent, via curl).
GPU_EMBEDDING_MODEL_URL = (
    "https://huggingface.co/nomic-ai/nomic-embed-text-v1.5-GGUF"
    "/resolve/main/nomic-embed-text-v1.5.Q8_0.gguf"
)
#: Répertoire du cache des modèles (monté en lecture seule dans /models).
GPU_EMBEDDING_MODELS_DIR = Path.home() / ".cache" / "iacorrect" / "models"
#: Nœud de rendu GPU (iGPU AMD) — option Linux uniquement.
GPU_EMBEDDING_DEVICE = "/dev/dri/renderD128"

_docker_ok: bool | None = None


def reset_sidecar_cache() -> None:
    """Réinitialise la détection mémoïsée de Docker (tests)."""
    global _docker_ok
    _docker_ok = None


def sidecar_mode() -> str:
    """Mode du sidecar : ``off`` pour désactiver, tout le reste = auto."""
    return (os.getenv("IACORRECT_GPU_SIDECAR") or "auto").strip().lower()


def docker_cli_present() -> bool:
    """True si la CLI ``docker`` est dans le PATH (détection sans subprocess)."""
    return shutil.which("docker") is not None


def docker_available() -> bool:
    """True si la CLI docker répond (daemon joignable), mémoïsé par processus."""
    global _docker_ok
    if _docker_ok is None:
        _docker_ok = (
            docker_cli_present() and _quiet(["docker", "version"], timeout=10).returncode == 0
        )
    return _docker_ok


def _quiet(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """subprocess.run sans jamais lever d'exception (timeout/OSError → rc 127)."""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr="")


def _target_url() -> str | None:
    """Cible du sidecar, cohérente avec la détection auto (P1-4).

    Chaîne vide = détection explicitement désactivée → pas de sidecar.
    """
    override = os.getenv("IACORRECT_EMBEDDING_AUTO_URL")
    target = DEFAULT_GPU_EMBEDDING_URL if override is None else override.strip()
    return target or None


def image_present(image: str) -> bool:
    """True si l'image Docker est déjà locale (pas de pull automatique :
    un pull initial peut durer plusieurs minutes, hors du temps d'attente
    d'un sidecar)."""
    return _quiet(["docker", "image", "inspect", image]).returncode == 0


def model_path() -> Path:
    """Chemin du fichier GGUF dans le cache utilisateur."""
    name = (os.getenv("IACORRECT_GPU_SIDECAR_MODEL") or "").strip() or GPU_EMBEDDING_MODEL_FILE
    return GPU_EMBEDDING_MODELS_DIR / name


def _download_model(dest: Path) -> bool:
    """Télécharge le modèle GGUF via curl (atomique : .part puis replace)."""
    if shutil.which("curl") is None:
        logger.warning(
            "Sidecar GPU : modèle absent (%s) et curl introuvable — embeddings CPU.", dest
        )
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    logger.info("Sidecar GPU : téléchargement du modèle vers %s ...", dest)
    if (
        _quiet(["curl", "-sL", "-o", str(tmp), GPU_EMBEDDING_MODEL_URL], timeout=600).returncode
        != 0
    ):
        tmp.unlink(missing_ok=True)
        logger.warning("Sidecar GPU : téléchargement du modèle échoué — embeddings CPU.")
        return False
    tmp.replace(dest)
    return True


def _run_args(target: str, image: str, model_file: str, models_dir: Path) -> list[str]:
    """Commande ``docker run`` du sidecar (mêmes flags que iacorrect-gpu-server)."""
    port = urlsplit(target).port or 80
    args: list[str] = ["docker", "run", "-d", "--name", GPU_EMBEDDING_CONTAINER]
    if Path(GPU_EMBEDDING_DEVICE).exists():  # iGPU AMD : Linux uniquement
        args += ["--device", f"{GPU_EMBEDDING_DEVICE}:{GPU_EMBEDDING_DEVICE}"]
    args += [
        "-v",
        f"{models_dir}:/models:ro",
        "-p",
        f"{port}:8080",
        image,
        "-m",
        f"/models/{model_file}",
        "--host",
        "0.0.0.0",
        "--port",
        "8080",
        "-ngl",
        "99",
        "-c",
        "2048",
        "-b",
        "2048",
        "-ub",
        "2048",
        "--embeddings",
    ]
    return args


def ensure_gpu_sidecar(timeout: float = 30.0) -> str | None:
    """Retourne l'URL d'un serveur d'embeddings GPU joignable, ou None.

    Déclenchement : serveur déjà joignable → URL retournée sans effet de
    bord ; sinon (mode auto, Docker joignable, image locale, modèle
    disponible/téléchargé) le conteneur est (re)lancé puis attendu jusqu'à
    ``timeout`` secondes. Toute anomalie (docker absent, image manquante,
    port occupé, timeout) retourne None : l'appelant retombe sur le CPU.

    Note : les lancements concurrents se neutralisent mutuellement
    (``docker rm -f`` avant run) — un cas limite acceptable pour un outil
    CLI ponctuel.
    """
    if sidecar_mode() == "off":
        return None
    target = _target_url()
    if target is None:  # IACORRECT_EMBEDDING_AUTO_URL vide : tout est désactivé
        return None
    if probe_embedding_server(target):
        return target
    if not docker_available():
        logger.info("Sidecar GPU indisponible : Docker absent — embeddings CPU.")
        return None
    image = (os.getenv("IACORRECT_GPU_SIDECAR_IMAGE") or "").strip() or GPU_EMBEDDING_IMAGE
    if not image_present(image):
        logger.warning(
            "Sidecar GPU : image %s absente — lancez `docker pull %s` "
            "(ou utilisez iacorrect-gpu-server) — embeddings CPU.",
            image,
            image,
        )
        return None
    model_file = (
        os.getenv("IACORRECT_GPU_SIDECAR_MODEL") or ""
    ).strip() or GPU_EMBEDDING_MODEL_FILE
    model = model_path()
    if not model.is_file() and not _download_model(model):
        return None
    # (Re)démarrage idempotent du conteneur.
    _quiet(["docker", "rm", "-f", GPU_EMBEDDING_CONTAINER])
    logger.info(
        "Sidecar GPU : lancement du conteneur %s sur %s ...", GPU_EMBEDDING_CONTAINER, target
    )
    run = _quiet(_run_args(target, image, model_file, GPU_EMBEDDING_MODELS_DIR), timeout=120)
    if run.returncode != 0:
        logger.warning(
            "Sidecar GPU : docker run échoué (%s) — embeddings CPU.",
            run.stderr.strip().splitlines()[-1] if run.stderr.strip() else "erreur inconnue",
        )
        return None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe_embedding_server(target):
            logger.info("Sidecar GPU prêt (%s) — embeddings GPU automatiques.", target)
            return target
        time.sleep(0.5)
    logger.warning(
        "Sidecar GPU : aucune réponse après %.0f s — voir `docker logs %s`.",
        timeout,
        GPU_EMBEDDING_CONTAINER,
    )
    return None
