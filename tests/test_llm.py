"""Unit tests for LLMClient, JSON extraction, retries, and UsageAccumulator."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx

from iacorrect.cli import _confirm_summarize_parallel
from iacorrect.llm import (
    LLMClient,
    UsageAccumulator,
    _is_transient_400,
    extract_json_object,
    strip_thinking,
)


class TestLlmClient(unittest.TestCase):
    def test_strip_thinking_and_extract_json_object(self) -> None:
        raw = '<think>internal reasoning</think>\n```json\n{"problem": "bug", "ok": true}\n```'
        self.assertEqual(strip_thinking("<think>x</think>OK"), "OK")
        parsed = extract_json_object(raw)
        self.assertEqual(parsed, {"problem": "bug", "ok": True})

        wrapped = 'Here is the output: {"a": 1, "b": "two"} trailing text'
        self.assertEqual(extract_json_object(wrapped), {"a": 1, "b": "two"})

    def test_chat_json_retries_then_succeeds_and_accumulates_usage(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            body = json.loads(request.content.decode("utf-8"))
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            content = "not valid json" if calls == 1 else '{"intent": "fix"}'
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": content}}],
                    "usage": {
                        "prompt_tokens": 100 * calls,
                        "completion_tokens": 20,
                        "total_tokens": 100 * calls + 20,
                        "prompt_tokens_details": {"cached_tokens": 50},
                    },
                },
            )

        client = LLMClient("http://mock.local/v1", "qwen4:32b")
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
        )
        usage = UsageAccumulator()
        with client:
            out = client.chat_json("sys", "usr", usage=usage)

        self.assertEqual(out, {"intent": "fix"})
        self.assertEqual(calls, 2)
        metrics = usage.to_metrics(tool_calls=3, elapsed_s=1.25)
        self.assertEqual(metrics["llm_calls"], 2)
        self.assertEqual(metrics["tool_calls"], 3)
        self.assertEqual(metrics["prompt_tokens"], 300)
        self.assertEqual(metrics["cached_tokens"], 100)
        self.assertEqual(metrics["peak_prompt_tokens"], 200)
        self.assertEqual(metrics["elapsed_s"], 1.25)

    def test_chat_json_raises_after_two_malformed_responses(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": "still bad"}}]},
            )

        client = LLMClient("http://mock.local/v1", "qwen4:32b")
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
        )
        with client, self.assertRaises(ValueError):
            client.chat_json("sys", "usr")

    def test_confirm_summarize_parallel_prompt(self) -> None:
        with patch("builtins.input", return_value="y"):
            self.assertTrue(
                _confirm_summarize_parallel("qwen2.5-coder:7b", "http://localhost:11434/v1", 4)
            )
        with patch("builtins.input", return_value="n"):
            self.assertFalse(
                _confirm_summarize_parallel("qwen2.5-coder:7b", "http://localhost:11434/v1", 4)
            )
        with patch("builtins.input", side_effect=EOFError):
            self.assertFalse(
                _confirm_summarize_parallel("qwen2.5-coder:7b", "http://localhost:11434/v1", 4)
            )


def _client_with(handler, max_retries: int = 3) -> LLMClient:
    """LLMClient whose transport serves `handler` (MockTransport pattern)."""
    client = LLMClient("http://mock.local/v1", "qwen4:32b", max_retries=max_retries)
    client._client = httpx.Client(
        base_url="http://mock.local/v1",
        transport=httpx.MockTransport(handler),
    )
    return client


_OK_BODY = {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}


class TestTransient400Retry(unittest.TestCase):
    """400s are only retried when the body signals a transient overload."""

    def test_is_transient_400_helper(self) -> None:
        self.assertTrue(_is_transient_400(httpx.Response(400, text="high demand")))
        self.assertTrue(_is_transient_400(httpx.Response(400, text="Try Again Shortly")))
        self.assertTrue(_is_transient_400(httpx.Response(400, text="TEMPORARILY unavailable")))
        self.assertFalse(_is_transient_400(httpx.Response(400, text="model not found")))
        self.assertFalse(_is_transient_400(None))

    def test_transient_400_is_retried_then_succeeds(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "The service is currently experiencing high demand. "
                            "Please try again shortly."
                        }
                    },
                )
            return httpx.Response(200, json=_OK_BODY)

        with _client_with(handler) as client, patch("time.sleep"):
            msg, _usage = client.chat_raw([{"role": "user", "content": "hi"}])

        self.assertEqual(msg["content"], "ok")
        self.assertEqual(calls, 2)

    def test_genuine_400_is_not_retried(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(400, json={"error": {"message": "model 'x' not found"}})

        with (
            _client_with(handler) as client,
            patch("time.sleep"),
            self.assertRaises(httpx.HTTPStatusError) as ctx,
        ):
            client.chat_raw([{"role": "user", "content": "hi"}])

        self.assertEqual(ctx.exception.response.status_code, 400)
        self.assertEqual(calls, 1)  # no retry on a genuine client error

    def test_transient_400_exhausts_retries(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                400, json={"error": {"message": "service temporarily overloaded"}}
            )

        with (
            _client_with(handler, max_retries=2) as client,
            patch("time.sleep"),
            self.assertRaises(httpx.HTTPStatusError),
        ):
            client.chat_raw([{"role": "user", "content": "hi"}])

        self.assertEqual(calls, 3)  # 1 initial call + 2 retries

    def test_429_still_retried(self) -> None:
        calls = 0

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(429, json={"error": {"message": "rate limited"}})
            return httpx.Response(200, json=_OK_BODY)

        with _client_with(handler) as client, patch("time.sleep"):
            _msg, _usage = client.chat_raw([{"role": "user", "content": "hi"}])

        self.assertEqual(calls, 2)


class TestP29JsonRepair(unittest.TestCase):
    """P2-9 : réparation de JSON tronqué par ``max_tokens`` + fences ouvertes."""

    def test_repair_closes_open_string_and_braces(self) -> None:
        from iacorrect.llm import _repair_truncated_json

        repaired = _repair_truncated_json('{"a": 1, "b": "unclosed text')
        self.assertIsNotNone(repaired)
        self.assertEqual(json.loads(repaired), {"a": 1, "b": "unclosed text"})

    def test_repair_closes_nested_delimiters(self) -> None:
        from iacorrect.llm import _repair_truncated_json

        repaired = _repair_truncated_json('{"a": [1, 2, {"b": "x"}')
        self.assertIsNotNone(repaired)
        self.assertEqual(json.loads(repaired), {"a": [1, 2, {"b": "x"}]})

    def test_repair_trims_trailing_commas(self) -> None:
        from iacorrect.llm import _repair_truncated_json

        repaired = _repair_truncated_json('{"a": 1,')
        self.assertEqual(json.loads(repaired or ""), {"a": 1})

    def test_repair_returns_none_when_balanced(self) -> None:
        from iacorrect.llm import _repair_truncated_json

        self.assertIsNone(_repair_truncated_json('{"a": "ok"}'))
        self.assertIsNone(_repair_truncated_json("no object here"))

    def test_extract_json_object_repairs_truncation(self) -> None:
        # Troncature en cours de valeur chaîne : la réparation referme.
        raw = '{"kind": "bug", "problem": "le service plante quand'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["kind"], "bug")

    def test_extract_json_object_handles_unclosed_fence(self) -> None:
        # Fence ```json non refermée (troncature au milieu du bloc).
        raw = 'Voici le diagnostic :\n```json\n{"kind": "question", "intent": "expliquer"}'
        parsed = extract_json_object(raw)
        self.assertEqual(parsed, {"kind": "question", "intent": "expliquer"})

    def test_extract_json_object_still_raises_on_garbage(self) -> None:
        with self.assertRaises((json.JSONDecodeError, ValueError)):
            extract_json_object("aucun JSON du tout")


class TestP29ReasoningEffort(unittest.TestCase):
    """P2-9 : ``reasoning_effort`` optionnel, absent du payload par défaut."""

    def _client_with_capture(self, bodies: list[dict]) -> LLMClient:
        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

        client = LLMClient("http://mock.local/v1", "m")
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
        )
        return client

    def test_reasoning_effort_omitted_by_default(self) -> None:
        bodies: list[dict] = []
        with self._client_with_capture(bodies) as client:
            client.chat_raw([{"role": "user", "content": "hi"}])
        self.assertNotIn("reasoning_effort", bodies[0])

    def test_reasoning_effort_sent_when_configured(self) -> None:
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}],
                },
            )

        client = LLMClient(
            "http://mock.local/v1", "m", reasoning_effort="none"
        )
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
        )
        with client:
            client.chat_raw([{"role": "user", "content": "hi"}])
        self.assertEqual(bodies[0]["reasoning_effort"], "none")

    def test_chat_json_doubles_budget_on_retry_capped_at_4096(self) -> None:
        budgets: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            budgets.append(body["max_tokens"])
            # Première réponse : JSON invalide → retry avec budget doublé.
            content = "pas du JSON" if len(budgets) == 1 else '{"ok": true}'
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": content}}]},
            )

        client = LLMClient("http://mock.local/v1", "m")
        client._client = httpx.Client(
            base_url="http://mock.local/v1",
            transport=httpx.MockTransport(handler),
        )
        with client, patch("time.sleep"):
            out = client.chat_json("sys", "usr", max_tokens=3000)
        self.assertEqual(out, {"ok": True})
        self.assertEqual(budgets, [3000, 4096])  # 3000*2 = 6000 → plafonné 4096


if __name__ == "__main__":
    unittest.main()
