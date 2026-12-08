"""OpenAI-compatible LLM client for llama-server / Ollama."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

# Statuts HTTP retentables (serveur occupé / surchargé / passerelle)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> reasoning blocks if emitted in content."""
    return _THINK_RE.sub("", text).strip()


def extract_json_object(text: str) -> dict:
    """Extract a JSON object from raw LLM output."""
    cleaned = strip_thinking(text)
    m = _FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


@dataclass
class UsageAccumulator:
    """Tracks token usage and LLM call counts across a multi-turn flow."""

    llm_calls: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    peak_prompt_tokens: int = 0

    def add(self, usage_dict: dict | None) -> None:
        self.llm_calls += 1
        if not usage_dict:
            return
        pt = int(usage_dict.get("prompt_tokens") or 0)
        ct = int(usage_dict.get("completion_tokens") or 0)
        tt = int(usage_dict.get("total_tokens") or (pt + ct))
        details = usage_dict.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or 0)

        self.prompt_tokens += pt
        self.cached_tokens += cached
        self.completion_tokens += ct
        self.total_tokens += tt
        if pt > self.peak_prompt_tokens:
            self.peak_prompt_tokens = pt

    def to_metrics(self, tool_calls: int, elapsed_s: float) -> dict:
        """Export accumulated usage and timing into a standard metrics dict."""
        return {
            "llm_calls": self.llm_calls,
            "tool_calls": tool_calls,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "peak_prompt_tokens": self.peak_prompt_tokens,
            "elapsed_s": elapsed_s,
        }


class LLMClient:
    """Minimal OpenAI-compatible chat completions client."""

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = 180.0,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.max_retries = max(0, max_retries)
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LLMClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _post_chat(self, payload: dict) -> httpx.Response:
        """POST /chat/completions avec retry + backoff exponentiel.

        Couvre les cas « serveur LLM occupé » : timeouts, erreurs de
        transport, 429 et 5xx. Les 4xx non retentables (400, 401, 404…)
        sont propagés immédiatement.
        """
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._client.post("/chat/completions", json=payload)
                resp.raise_for_status()
                return resp
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = status is None or status in _RETRYABLE_STATUS
                last = exc
                if not retryable or attempt >= self.max_retries:
                    raise
                delay = min(60.0, 2.0**attempt) + random.uniform(0.0, 1.0)
                logger.warning(
                    "LLM request failed (%s: %s) — retry %d/%d in %.1fs",
                    type(exc).__name__,
                    str(exc).splitlines()[0][:120] if str(exc) else "-",
                    attempt + 1,
                    self.max_retries,
                    delay,
                )
                time.sleep(delay)
        raise last if last is not None else RuntimeError("retry loop exhausted")

    def health_check(self) -> dict:
        resp = self._client.get("/models")
        resp.raise_for_status()
        return resp.json()

    def chat_raw(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = True,
    ) -> tuple[dict, dict]:
        """Execute a chat completion returning (message_dict, usage_dict)."""
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if tools is not None:
            payload["tools"] = tools
        if disable_thinking:
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        resp = self._post_chat(payload)
        data = resp.json()
        msg = data["choices"][0]["message"]
        if msg.get("content"):
            msg["content"] = strip_thinking(msg["content"])
        return msg, data.get("usage") or {}

    def chat(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        disable_thinking: bool = False,
        usage: UsageAccumulator | None = None,
    ) -> str:
        msg, raw_usage = self.chat_raw(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            temperature=temperature,
            disable_thinking=disable_thinking,
        )
        if usage is not None:
            usage.add(raw_usage)
        return msg.get("content") or ""

    def chat_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1024,
        disable_thinking: bool = True,
        usage: UsageAccumulator | None = None,
    ) -> dict:
        last_err: Exception | None = None
        prompt_user = user
        for _ in range(2):
            raw = self.chat(
                system=system,
                user=prompt_user,
                max_tokens=max_tokens,
                temperature=0.05,
                disable_thinking=disable_thinking,
                usage=usage,
            )
            try:
                return extract_json_object(raw)
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                last_err = exc
                prompt_user = f"{user}\n\nIMPORTANT: Return ONLY a valid JSON object, no markdown."
        raise ValueError(f"Failed to parse JSON from LLM after 2 attempts: {last_err}")
