"""Text embeddings: local CPU ONNX (fastembed) or remote OpenAI-compatible HTTP server."""

from __future__ import annotations

import logging
import os
import struct
import time
from pathlib import Path

import httpx
from fastembed import TextEmbedding

logger = logging.getLogger(__name__)

# Heartbeat logging during long embedding phases (only for sizable batches)
_PROGRESS_LOG_INTERVAL_S = 30.0
_PROGRESS_LOG_MIN_TEXTS = 128


def pack_vector(vec: list[float]) -> bytes:
    """Pack float list into little-endian float32 bytes for sqlite-vec."""
    return struct.pack(f"{len(vec)}f", *vec)


class Embedder:
    """Wrapper around fastembed.TextEmbedding with automatic e5 prefixing and dim detection."""

    def __init__(self, model_name: str, cache_dir: Path, threads: int | None = None) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._threads = threads if threads is not None else (os.cpu_count() or 1)
        self._is_e5 = "e5" in model_name.lower()
        self._model: TextEmbedding | None = None
        self._dim: int | None = None

    def _get_model(self) -> TextEmbedding:
        if self._model is None:
            self._model = TextEmbedding(
                model_name=self.model_name,
                cache_dir=str(self.cache_dir),
                threads=self._threads,
            )
        return self._model

    @property
    def dim(self) -> int:
        if self._dim is None:
            for info in TextEmbedding.list_supported_models():
                if info["model"].lower() == self.model_name.lower():
                    self._dim = int(info["dim"])
                    break
            if self._dim is None:
                self._dim = len(self.embed_query("dimension check"))
        return self._dim

    def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        """Embed document/symbol passages in batches, with heartbeat logs on large batches."""
        if not texts:
            return []
        prepared = [f"passage: {t}" if self._is_e5 else t for t in texts]
        model = self._get_model()
        total = len(prepared)
        if total < _PROGRESS_LOG_MIN_TEXTS:
            return [vec.tolist() for vec in model.embed(prepared, batch_size=batch_size)]
        t0 = time.perf_counter()
        last_log = t0
        out: list[list[float]] = []
        for done, vec in enumerate(model.embed(prepared, batch_size=batch_size), 1):
            out.append(vec.tolist())
            now = time.perf_counter()
            if now - last_log >= _PROGRESS_LOG_INTERVAL_S:
                elapsed = now - t0
                rate = done / elapsed if elapsed > 0 else 0.0
                eta = (total - done) / rate if rate > 0 else 0.0
                logger.info(
                    "Embedding progress: %d/%d texts (%.1f%%) | %.1f sym/s | elapsed=%.0fs | eta=%.0fs",
                    done,
                    total,
                    100.0 * done / total,
                    rate,
                    elapsed,
                    eta,
                )
                last_log = now
        return out

    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query."""
        prepared = f"query: {text}" if self._is_e5 else text
        model = self._get_model()
        vec = next(iter(model.embed([prepared])))
        return vec.tolist()


class RemoteEmbedderError(RuntimeError):
    """Raised when the remote embeddings server is unreachable or returns a bad response."""


class RemoteEmbedder:
    """Embeddings via an OpenAI-compatible HTTP server (e.g. llama.cpp Vulkan GPU).

    Same contract as :class:`Embedder` (:class:`~iacorrect.protocols.EmbedderProtocol`),
    so it can be injected wherever an embedder is expected. The server must expose
    ``POST {base_url}/embeddings`` accepting ``{"model": ..., "input": [str, ...]}``
    and returning OpenAI-shaped ``{"data": [{"index": i, "embedding": [...]}, ...]}``.

    ``model_name`` is the vector-space identity stored in the index metadata
    (``embedding_model``) so switching server or backend forces a full rebuild
    instead of silently mixing vector spaces of the same dimension.
    """

    def __init__(
        self,
        base_url: str,
        model: str = "text-embedding",
        timeout: float = 120.0,
        max_retries: int = 3,
    ) -> None:
        url = base_url.rstrip("/")
        # Identity stored in index metadata: matches config.effective_embedding_model
        # (raw URL, without the /embeddings path suffix).
        self.model_name = f"remote:{url}"
        if not url.endswith("/embeddings"):
            url = f"{url}/embeddings"
        self.endpoint = url
        self.model = model
        self._client = httpx.Client(timeout=timeout)
        self._max_retries = max_retries
        # The heartbeat logger below is the single progress signal for remote
        # embedding: per-request httpx INFO lines would otherwise flood stderr
        # during long indexing runs.
        logging.getLogger("httpx").setLevel(logging.WARNING)

    @property
    def dim(self) -> int:
        return len(self.embed_query("dimension check"))

    def _post(self, texts: list[str]) -> list[list[float]]:
        payload = {"model": self.model, "input": texts}
        for attempt in range(self._max_retries + 1):
            try:
                resp = self._client.post(self.endpoint, json=payload)
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise RemoteEmbedderError(
                        f"Serveur d'embeddings injoignable ({self.endpoint}) : {exc}"
                    ) from exc
                time.sleep(min(2**attempt, 8))
                continue
            if resp.status_code >= 500 or resp.status_code == 429:
                if attempt >= self._max_retries:
                    raise RemoteEmbedderError(
                        f"Serveur d'embeddings en erreur HTTP {resp.status_code} "
                        f"({self.endpoint}) : {resp.text[:200]}"
                    )
                time.sleep(min(2**attempt, 8))
                continue
            if resp.status_code != 200:
                raise RemoteEmbedderError(
                    f"Serveur d'embeddings : HTTP {resp.status_code} "
                    f"({self.endpoint}) : {resp.text[:300]}"
                )
            try:
                data = resp.json()["data"]
            except (ValueError, KeyError, TypeError) as exc:
                raise RemoteEmbedderError(
                    f"Réponse d'embeddings inattendue ({self.endpoint}) : {resp.text[:200]}"
                ) from exc
            return [item["embedding"] for item in sorted(data, key=lambda d: d.get("index", 0))]
        raise RemoteEmbedderError(f"POST {self.endpoint} : échec après retries")  # pragma: no cover

    def embed_passages(self, texts: list[str], batch_size: int = 16) -> list[list[float]]:
        """Embed passages over HTTP in batches, with the same heartbeat logs as Embedder."""
        if not texts:
            return []
        total = len(texts)
        out: list[list[float]] = []
        t0 = time.perf_counter()
        last_log = t0
        done = 0
        for i in range(0, total, batch_size):
            chunk = texts[i : i + batch_size]
            out.extend(self._post(chunk))
            done += len(chunk)
            now = time.perf_counter()
            if total >= _PROGRESS_LOG_MIN_TEXTS and now - last_log >= _PROGRESS_LOG_INTERVAL_S:
                elapsed = now - t0
                rate = done / elapsed if elapsed > 0 else 0.0
                eta = (total - done) / rate if rate > 0 else 0.0
                logger.info(
                    "Embedding progress: %d/%d texts (%.1f%%) | %.1f sym/s | elapsed=%.0fs | eta=%.0fs",
                    done,
                    total,
                    100.0 * done / total,
                    rate,
                    elapsed,
                    eta,
                )
                last_log = now
        return out

    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query over HTTP."""
        return self._post([text])[0]


# --- P1-4 : détection automatique du serveur d'embeddings GPU ---

#: URL du serveur d'embeddings GPU par défaut (conteneur ``iacorrect-embed-gpu``,
#: voir docs/CONFIGURATION.md). Surchageable via IACORRECT_EMBEDDING_AUTO_URL.
DEFAULT_GPU_EMBEDDING_URL = "http://localhost:8090/v1"

_gpu_url_cache: str | None = None
_gpu_url_probed = False


def probe_embedding_server(base_url: str, timeout: float = 2.0) -> bool:
    """True si un serveur OpenAI-compatible répond sur ``{base_url}/models``.

    Sonde légère (GET, timeout court) utilisée pour décider si les embeddings
    GPU sont disponibles sans tenter un premier appel d'embeddings complet.
    """
    url = base_url.rstrip("/") + "/models"
    try:
        resp = httpx.get(url, timeout=timeout)
    except httpx.HTTPError:
        return False
    return resp.status_code == 200


_embeddings_support_cache: dict[str, bool] = {}


def probe_embeddings_endpoint(base_url: str, timeout: float = 3.0) -> bool:
    """URL-2 : True si ``{base_url}/embeddings`` existe et accepte un POST.

    Sonde de ``[embeddings] base_url = "same"`` (même serveur d'inférence
    que le LLM) : POST minimal ``{"input": "ping"}`` — sans champ ``model``,
    accepté par les serveurs qui l'ignorent (llama.cpp et compatibles) —
    avec un timeout court. Ne lève jamais : toute erreur réseau ou HTTP vaut
    « non supporté ». Le résultat est mémoïsé par URL (process-wide) pour ne
    pas sonder à chaque résolution.
    """
    url = base_url.rstrip("/") + "/embeddings"
    if url in _embeddings_support_cache:
        return _embeddings_support_cache[url]
    try:
        resp = httpx.post(url, json={"input": "ping"}, timeout=timeout)
        supported = resp.status_code == 200
    except Exception:  # la sonde ne doit jamais casser le chargement de config
        supported = False
    _embeddings_support_cache[url] = supported
    return supported


def reset_embeddings_probe_cache() -> None:
    """Vide la mémo des sondes /v1/embeddings (tests)."""
    _embeddings_support_cache.clear()


def auto_gpu_target_url() -> str | None:
    """Cible de la détection GPU auto, ou None si explicitement désactivée.

    Source de vérité unique (P3-8) partagée par :func:`detect_gpu_embedding_url`
    (P1-4) et le sidecar GPU (:func:`iacorrect.gpu_sidecar.ensure_gpu_sidecar`,
    P1-7) : ``IACORRECT_EMBEDDING_AUTO_URL`` surcharge la cible par défaut
    (:data:`DEFAULT_GPU_EMBEDDING_URL`) ; une chaîne vide désactive
    explicitement la détection — et le sidecar — sans repli.
    """
    override = os.getenv("IACORRECT_EMBEDDING_AUTO_URL")
    target = DEFAULT_GPU_EMBEDDING_URL if override is None else override.strip()
    return target or None


def detect_gpu_embedding_url() -> str | None:
    """URL du serveur GPU auto-détecté, ou None (memoïsé par processus).

    Cible : :func:`auto_gpu_target_url` (``IACORRECT_EMBEDDING_AUTO_URL``
    surcharge, chaîne vide = désactive la détection). La détection n'est
    effectuée qu'une fois par processus : le coût de la sonde n'est pas
    répété à chaque appel.
    """
    global _gpu_url_cache, _gpu_url_probed
    if not _gpu_url_probed:
        target = auto_gpu_target_url()
        if target and probe_embedding_server(target):
            _gpu_url_cache = target
            logger.info(
                "Serveur d'embeddings GPU détecté (%s) — embeddings GPU automatiques.", target
            )
        else:
            _gpu_url_cache = None
            logger.info("Aucun serveur d'embeddings GPU détecté — embeddings CPU.")
        _gpu_url_probed = True
    return _gpu_url_cache


def reset_gpu_detection_cache() -> None:
    """Réinitialise la détection mémoïsée (tests)."""
    global _gpu_url_cache, _gpu_url_probed
    _gpu_url_cache = None
    _gpu_url_probed = False


def resolve_embedding_url(explicit_url: str | None) -> str | None:
    """URL effective du serveur d'embeddings : config explicite > auto-détection.

    Point de convergence unique entre :func:`make_embedder` (choix du backend)
    et :func:`iacorrect.config.effective_embedding_model` (identité vectorielle
    journalisée dans l'index) : les deux doivent voir le même serveur, sinon
    les gardes de cohérence (P0-2) compareraient deux identités divergentes.
    """
    if explicit_url:
        return explicit_url
    return detect_gpu_embedding_url()


def make_embedder(
    model_name: str,
    cache_dir: Path,
    embedding_url: str | None = None,
    threads: int | None = None,
) -> Embedder | RemoteEmbedder:
    """Build the embedder for a settings pair.

    Backend selection (P1-4) : an explicitly configured URL
    (``IACORRECT_EMBEDDING_URL`` or ``[embeddings].base_url``) always wins;
    otherwise the well-known GPU
    embedding server is auto-detected (see :func:`detect_gpu_embedding_url`)
    and used when reachable, with a local fastembed CPU fallback.
    """
    url = resolve_embedding_url(embedding_url)
    if url:
        return RemoteEmbedder(url)
    return Embedder(model_name, cache_dir, threads=threads)
