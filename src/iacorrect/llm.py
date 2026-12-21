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

# Certains fournisseurs classent la surcharge transitoire en HTTP 400 au lieu
# de 429/503 (observé via OpenCode sur GitHub Actions : « 400 The service is
# currently experiencing high demand … try again shortly »). Un 400 n'est
# retenté que si son corps contient l'un de ces marqueurs (insensible à la
# casse) ; les vrais 400 (requête invalide, modèle inconnu…) restent propagés.
_TRANSIENT_400_MARKERS = ("high demand", "try again shortly", "temporarily")

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)
# P2-9 : fence ```json non refermée (réponse tronquée avant la clôture) —
# on récupère tout ce qui suit l'ouverture, la réparation fait le reste.
_UNCLOSED_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\r?\n(\{.*)\Z", re.DOTALL | re.IGNORECASE)


def strip_thinking(text: str) -> str:
    """Remove <think>...</think> reasoning blocks if emitted in content."""
    return _THINK_RE.sub("", text).strip()


def _repair_truncated_json(text: str) -> str | None:
    """Referme une structure JSON tronquée par ``max_tokens`` (P2-9).

    Scan depuis le premier ``{`` en suivant l'état chaîne/échappement et la
    pile des délimiteurs ouverts ; referme la chaîne laissée ouverte, retire
    les virgules finales pendantes, puis ferme les délimiteurs en ordre
    inverse. Renvoie ``None`` si la structure est déjà équilibrée (ce n'est
    pas une troncature) ou si aucun objet n'est présent — ``json.loads``
    reste le juge final, cet outil ne fait que refermer.
    """
    start = text.find("{")
    if start == -1:
        return None
    body = text[start:]
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in body:
        if escape:
            escape = False
            continue
        if in_string:
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]" and stack:
            stack.pop()
    if not stack and not in_string and not escape:
        return None  # équilibré : pas une troncature, rien à refermer
    repaired = body
    if in_string:
        if escape:
            repaired += '"'  # \ traînant en fin : consomme l'échappement
        repaired += '"'  # referme la chaîne ouverte
    repaired = repaired.rstrip()
    while repaired.endswith(","):
        repaired = repaired[:-1].rstrip()
    while stack:
        opener = stack.pop()
        repaired += "}" if opener == "{" else "]"
    return repaired


def _repair_json_object(text: str) -> dict | None:
    """Extraction + réparation best-effort d'un JSON tronqué → dict (ou None)."""
    repaired = _repair_truncated_json(text)
    if repaired is None:
        return None
    try:
        obj = json.loads(repaired)
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def extract_json_object(text: str) -> dict:
    """Extract a JSON object from raw LLM output.

    P2-9 : gère les fences ```json non refermées (troncature) et tente une
    réparation best-effort du JSON tronqué (fermeture chaînes/délimiteurs)
    avant d'échouer.
    """
    cleaned = strip_thinking(text)
    m = _FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1)
    else:
        m_open = _UNCLOSED_FENCE_RE.search(cleaned)
        if m_open:
            cleaned = m_open.group(1)
        else:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end != -1 and end > start:
                cleaned = cleaned[start : end + 1]
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        repaired = _repair_truncated_json(cleaned)
        if repaired is None:
            raise
        return json.loads(repaired)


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

    def snapshot(self) -> dict[str, int]:
        """Point-in-time copy of the counters (per-phase metrics deltas)."""
        return {
            "llm_calls": self.llm_calls,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "peak_prompt_tokens": self.peak_prompt_tokens,
        }


def _is_transient_400(response: httpx.Response | None) -> bool:
    """True when a 400 response body indicates a transient overload.

    Providers sometimes mislabel overload as HTTP 400 instead of 429/503.
    Only bodies matching a known marker are retried; genuine client errors
    stay non-retryable.
    """
    if response is None:
        return False
    try:
        body = response.text.lower()
    except Exception:  # body unreadable → treat as a genuine 400
        return False
    return any(marker in body for marker in _TRANSIENT_400_MARKERS)


class LLMClient:
    """Minimal OpenAI-compatible chat completions client."""

    def __init__(
        self,
        base_url: str,
        model: str,
        timeout: float = 180.0,
        max_retries: int = 3,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.max_retries = max(0, max_retries)
        # Jeton Bearer optionnel (endpoints protégés type Strata/OpenRouter) :
        # posé via les en-têtes par défaut du client, jamais journalisé.
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout, headers=headers)
        # P2-9 : pilotage propre du raisonnement des modèles hybrides
        # (ex. gemma4:26b, ``reasoning_effort: "none"``). ``None`` (défaut) =
        # aucun champ ajouté au payload → zéro rupture sur les backends qui
        # l'ignorent ou ne le supportent pas.
        self.reasoning_effort = reasoning_effort

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> LLMClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _post_chat(self, payload: dict) -> httpx.Response:
        """POST /chat/completions avec retry + backoff exponentiel.

        Couvre les cas « serveur LLM occupé » : timeouts, erreurs de
        transport, 429 et 5xx, ainsi que les 400 dont le corps signale une
        surcharge transitoire (certains fournisseurs les classent à tort en
        400). Les autres 4xx (400 invalide, 401, 404…) sont propagés
        immédiatement.
        """
        attempt = 0
        while True:
            try:
                resp = self._client.post("/chat/completions", json=payload)
                resp.raise_for_status()
                return resp
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                response = getattr(exc, "response", None)
                status = getattr(response, "status_code", None)
                retryable = status is None or status in _RETRYABLE_STATUS
                if status == 400 and not retryable:
                    retryable = _is_transient_400(response)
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
                attempt += 1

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
        if self.reasoning_effort:
            # P2-9 : champ OpenAI standard, ignoré par les backends qui ne le
            # connaissent pas ; permet ``"none"`` pour les modèles à raisonnement
            # intégré (gemma4:26b…) sans patch externe du client.
            payload["reasoning_effort"] = self.reasoning_effort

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
        budget = max_tokens
        for _ in range(2):
            raw = self.chat(
                system=system,
                user=prompt_user,
                max_tokens=budget,
                temperature=0.05,
                disable_thinking=disable_thinking,
                usage=usage,
            )
            try:
                return extract_json_object(raw)
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                last_err = exc
                prompt_user = f"{user}\n\nIMPORTANT: Return ONLY a valid JSON object, no markdown."
                # P2-9 : la troncature par ``max_tokens`` est la cause de
                # panne la plus fréquente — le retry double le budget (plafonné
                # à 4096) pour laisser le modèle terminer son JSON.
                budget = min(budget * 2, 4096)
        raise ValueError(f"Failed to parse JSON from LLM after 2 attempts: {last_err}")
