"""Structural typing protocols for dependency injection and testing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from iacorrect.llm import UsageAccumulator


class EmbedderProtocol(Protocol):
    """Protocol for text embedding providers."""

    @property
    def dim(self) -> int: ...

    def embed_passages(self, texts: list[str], batch_size: int = 64) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class LLMClientProtocol(Protocol):
    """Protocol for OpenAI-compatible LLM chat clients."""

    def chat_raw(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = True,
    ) -> tuple[dict, dict]: ...

    def chat(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = False,
        usage: UsageAccumulator | None = None,
    ) -> str: ...

    def chat_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        disable_thinking: bool = True,
        usage: UsageAccumulator | None = None,
    ) -> dict: ...
