"""Local CPU ONNX embeddings via fastembed."""

from __future__ import annotations

import logging
import os
import struct
import time
from pathlib import Path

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
        done = 0
        out: list[list[float]] = []
        for vec in model.embed(prepared, batch_size=batch_size):
            out.append(vec.tolist())
            done += 1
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
