"""Unit tests for LLMClient, JSON extraction, retries, and UsageAccumulator."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

import httpx

from iacorrect.cli import _confirm_summarize_parallel
from iacorrect.llm import LLMClient, UsageAccumulator, extract_json_object, strip_thinking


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


if __name__ == "__main__":
    unittest.main()
