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


if __name__ == "__main__":
    unittest.main()
