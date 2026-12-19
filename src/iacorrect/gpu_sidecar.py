"""P1-7 / E2 : sidecar GPU d'embeddings, lancé automatiquement.

Quand aucun serveur d'embeddings GPU n'est joignable (P1-4 a sondé sans
succès) et qu'aucune URL n'est configurée explicitement, IaCorrect peut
lancer lui-même le serveur d'embeddings (llama.cpp Vulkan, modèle
``nomic-embed-text-v1.5`` Q8_0, 768 dimensions) au lieu d'exiger une
installation manuelle.

Runtime utilisé, dans cet ordre (E2) :

1. ``docker`` — conteneur détaché ``iacorrect-embed-gpu`` ;
2. ``podman`` — même image, mêmes arguments (API compatible) ;
3. ``native`` — binaire ``llama-server`` du PATH, lancé détaché sur
   127.0.0.1 (log : ``~/.cache/iacorrect/sidecar.log``).

Le serveur survit au processus CLI et les commandes suivantes le retrouvent
via la détection auto (P1-4). Arrêt : ``docker rm -f iacorrect-embed-gpu``
(ou ``podman rm -f`` ; en mode natif, terminer le processus ``llama-server``
qui écoute sur le port).

Détection matérielle (GPU-1) : :func:`iacorrect.hardware.detect_hardware`
choisit l'image du conteneur (``:server-cuda`` pour NVIDIA,
``:server-vulkan`` sinon) et interdit tout lancement conteneur quand aucun
GPU n'est détecté (log explicite « embeddings : CPU fastembed »). La force
``IACORRECT_GPU_BACKEND`` (``cuda``/``vulkan``/``none``) court-circuite la
détection.

Variables d'environnement :
- ``IACORRECT_GPU_SIDECAR`` : ``off`` désactive tout lancement auto
  (défaut : ``auto`` — lancer si un runtime + image + modèle sont dispo) ;
- ``IACORRECT_GPU_SIDECAR_RUNTIME`` : force un runtime (``docker``,
  ``podman``, ``native``) ; défaut ``auto`` = détection dans l'ordre
  docker → podman → native ;
- ``IACORRECT_GPU_SIDECAR_IMAGE`` : image du conteneur (défaut : image
  choisie selon le matériel détecté — ``server-cuda`` ou ``server-vulkan``) ;
- ``IACORRECT_GPU_BACKEND`` : force le backend matériel (``cuda``,
  ``vulkan``, ``none``) ; défaut ``auto`` = détection (voir ci-dessus) ;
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

from iacorrect.embeddings import auto_gpu_target_url, probe_embedding_server
from iacorrect.hardware import detect_hardware

logger = logging.getLogger(__name__)

#: Nom du conteneur Docker du sidecar (idempotent : rm -f avant run).
GPU_EMBEDDING_CONTAINER = "iacorrect-embed-gpu"
#: Image llama.cpp Vulkan (serveur embeddings), même que ``iacorrect-gpu-server``.
#: C'est l'image par défaut ; GPU-1 : ``GPU_EMBEDDING_IMAGE_CUDA`` la remplace
#: quand la détection matérielle voit un GPU NVIDIA.
GPU_EMBEDDING_IMAGE = "ghcr.io/ggml-org/llama.cpp:server-vulkan"
#: Image llama.cpp CUDA (GPU NVIDIA), sélectionnée par la détection matérielle
#: (GPU-1) ; NVIDIA Container Toolkit requis côté hôte.
GPU_EMBEDDING_IMAGE_CUDA = "ghcr.io/ggml-org/llama.cpp:server-cuda"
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
#: Résultat de :func:`sidecar_runtime` (None = pas encore résolu ; le tuple
#: mémorise « résolu » pour distinguer None « aucun runtime » de « pas sondé »).
_runtime_cache: tuple[bool, str | None] | None = None


def reset_sidecar_cache() -> None:
    """Réinitialise les détections mémoïsées (Docker, runtime — tests)."""
    global _docker_ok, _runtime_cache
    _docker_ok = None
    _runtime_cache = None


def sidecar_mode() -> str:
    """Mode du sidecar : ``off`` pour désactiver, tout le reste = auto."""
    return (os.getenv("IACORRECT_GPU_SIDECAR") or "auto").strip().lower()


def sidecar_image() -> str:
    """Image du conteneur du sidecar, selon l'override ou le matériel (GPU-1).

    Priorité : ``IACORRECT_GPU_SIDECAR_IMAGE`` (override explicite), sinon
    détection matérielle — NVIDIA → image CUDA, Vulkan (ou indéterminé) →
    image Vulkan (défaut historique, aligné sur ``iacorrect-gpu-server``).
    """
    forced = (os.getenv("IACORRECT_GPU_SIDECAR_IMAGE") or "").strip()
    if forced:
        return forced
    if detect_hardware().backend == "cuda":
        return GPU_EMBEDDING_IMAGE_CUDA
    return GPU_EMBEDDING_IMAGE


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


def _podman_available() -> bool:
    """True si podman est installé et son machine/daemon répond (E2)."""
    return (
        shutil.which("podman") is not None
        and _quiet(["podman", "version"], timeout=10).returncode == 0
    )


def _native_server_bin() -> str | None:
    """Chemin du binaire ``llama-server`` (mode natif E2), ou None."""
    return shutil.which("llama-server")


def sidecar_runtime() -> str | None:
    """Runtime du sidecar : ``docker``, ``podman``, ``native`` ou None.

    Résolution (E2) : ``IACORRECT_GPU_SIDECAR_RUNTIME`` s'il force un runtime
    (valeur inconnue = avertissement puis détection auto), sinon détection
    dans l'ordre docker → podman → native. ``None`` = aucun runtime
    exploitable, ou sidecar désactivé. Mémoïsé par processus (voir
    :func:`reset_sidecar_cache`).
    """
    if sidecar_mode() == "off":
        return None
    global _runtime_cache
    if _runtime_cache is not None:
        return _runtime_cache[1]
    forced = (os.getenv("IACORRECT_GPU_SIDECAR_RUNTIME") or "").strip().lower()
    if forced and forced not in {"docker", "podman", "native"}:
        logger.warning(
            "Sidecar GPU : IACORRECT_GPU_SIDECAR_RUNTIME=%r inconnu — détection auto.",
            forced,
        )
        forced = ""
    runtime: str | None = None
    if forced:
        if forced == "docker":
            runtime = "docker" if docker_available() else None
        elif forced == "podman":
            runtime = "podman" if _podman_available() else None
        else:
            runtime = "native" if _native_server_bin() else None
        if runtime is None:
            logger.warning(
                "Sidecar GPU : runtime forcé %r indisponible — embeddings CPU.", forced
            )
    elif docker_available():
        runtime = "docker"
    elif _podman_available():
        runtime = "podman"
    elif _native_server_bin():
        runtime = "native"
    if runtime is None:
        logger.info("Sidecar GPU : aucun runtime (docker/podman/native) — embeddings CPU.")
    _runtime_cache = (True, runtime)
    return runtime


def _quiet(args: list[str], timeout: float | None = None) -> subprocess.CompletedProcess[str]:
    """subprocess.run sans jamais lever d'exception (timeout/OSError → rc 127)."""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(args, returncode=127, stdout="", stderr="")


def _target_url() -> str | None:
    """Cible du sidecar, cohérente avec la détection auto (P1-4).

    Déléguée à la source de vérité unique
    :func:`iacorrect.embeddings.auto_gpu_target_url` (P3-8) : chaîne vide
    = détection explicitement désactivée → pas de sidecar.
    """
    return auto_gpu_target_url()


def image_present(runtime: str, image: str) -> bool:
    """True si l'image est déjà locale pour ce runtime (pas de pull
    automatique : un pull initial peut durer plusieurs minutes, hors du
    temps d'attente d'un sidecar)."""
    return _quiet([runtime, "image", "inspect", image]).returncode == 0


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


def _run_args(runtime: str, target: str, image: str, model_file: str, models_dir: Path) -> list[str]:
    """Commande ``<runtime> run`` du sidecar (mêmes flags que iacorrect-gpu-server).

    ``runtime`` ∈ {``docker``, ``podman``} : API compatible, mêmes arguments.
    """
    port = urlsplit(target).port or 80
    args: list[str] = [runtime, "run", "-d", "--name", GPU_EMBEDDING_CONTAINER]
    if detect_hardware().backend == "cuda":
        # GPU-1 : NVIDIA → pas de nœud DRM, mais NVIDIA Container Toolkit.
        args += ["--gpus", "all"]
    elif Path(GPU_EMBEDDING_DEVICE).exists():  # iGPU AMD : Linux uniquement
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


def _native_args(target: str, model: Path) -> list[str]:
    """Commande ``llama-server`` du mode natif (E2) : binds sur 127.0.0.1,
    mêmes flags de vectorisation que le conteneur."""
    port = urlsplit(target).port or 80
    return [
        "llama-server",
        "-m",
        str(model),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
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


def _ensure_native(target: str, timeout: float) -> str | None:
    """Lance ``llama-server`` en natif (E2) : détaché, log dans le cache.

    Retourne l'URL une fois le serveur joignable, None sinon (jamais
    d'exception propagée : repli CPU garanti).
    """
    binary = _native_server_bin()
    if binary is None:
        logger.info("Sidecar GPU : llama-server introuvable — embeddings CPU.")
        return None
    model = model_path()
    if not model.is_file() and not _download_model(model):
        return None
    log_path = GPU_EMBEDDING_MODELS_DIR.parent / "sidecar.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(log_path, "ab") as log:
            subprocess.Popen(
                _native_args(target, model),
                stdout=log,
                stderr=log,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
    except OSError as exc:
        logger.warning("Sidecar GPU : lancement natif échoué (%s) — embeddings CPU.", exc)
        return None
    logger.info(
        "Sidecar GPU : llama-server lancé sur %s (log : %s) ...", target, log_path
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe_embedding_server(target):
            logger.info("Sidecar GPU prêt (%s) — embeddings GPU automatiques.", target)
            return target
        time.sleep(0.5)
    logger.warning("Sidecar GPU : aucune réponse après %.0f s — voir %s.", timeout, log_path)
    return None


def ensure_gpu_sidecar(timeout: float = 30.0) -> str | None:
    """Retourne l'URL d'un serveur d'embeddings GPU joignable, ou None.

    Déclenchement : serveur déjà joignable → URL retournée sans effet de
    bord ; sinon (mode auto, GPU détecté — GPU-1 —, runtime disponible :
    docker, podman ou natif, image locale ou modèle disponible/téléchargé)
    le serveur est (re)lancé puis attendu jusqu'à ``timeout`` secondes.
    Aucun GPU détecté → pas de conteneur inutile (log explicite, repli CPU).
    Toute anomalie (runtime absent, image manquante, port occupé, timeout)
    retourne None : l'appelant retombe sur le CPU.

    Note : les lancements concurrents se neutralisent mutuellement
    (``<runtime> rm -f`` avant run) — un cas limite acceptable pour un outil
    CLI ponctuel.
    """
    if sidecar_mode() == "off":
        return None
    target = _target_url()
    if target is None:  # IACORRECT_EMBEDDING_AUTO_URL vide : tout est désactivé
        return None
    if probe_embedding_server(target):
        return target
    if not detect_hardware().has_gpu:
        # GPU-1 : pas de conteneur inutile — log explicite, repli CPU.
        # (IACORRECT_GPU_BACKEND force la détection ; off est plus haut.)
        logger.info("Sidecar GPU : aucun GPU détecté — embeddings : CPU fastembed.")
        return None
    runtime = sidecar_runtime()
    if runtime is None:  # déjà journalisé par sidecar_runtime
        return None
    if runtime == "native":
        return _ensure_native(target, timeout)
    image = sidecar_image()
    if not image_present(runtime, image):
        logger.warning(
            "Sidecar GPU : image %s absente — lancez `%s pull %s` "
            "(ou utilisez iacorrect-gpu-server) — embeddings CPU.",
            image,
            runtime,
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
    _quiet([runtime, "rm", "-f", GPU_EMBEDDING_CONTAINER])
    logger.info(
        "Sidecar GPU : lancement du conteneur %s via %s sur %s ...",
        GPU_EMBEDDING_CONTAINER,
        runtime,
        target,
    )
    run = _quiet(
        _run_args(runtime, target, image, model_file, GPU_EMBEDDING_MODELS_DIR), timeout=120
    )
    if run.returncode != 0:
        logger.warning(
            "Sidecar GPU : %s run échoué (%s) — embeddings CPU.",
            runtime,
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
        "Sidecar GPU : aucune réponse après %.0f s — voir `%s logs %s`.",
        timeout,
        runtime,
        GPU_EMBEDDING_CONTAINER,
    )
    return None
