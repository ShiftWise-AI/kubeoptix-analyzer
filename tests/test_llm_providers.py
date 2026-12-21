from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from agent.config import Settings
from agent.llm import (
    AnthropicProvider,
    GeminiProvider,
    LLMError,
    OpenAIProvider,
    XAIProvider,
    normalize_provider,
)


TOOLS = [{
    "type": "function",
    "function": {
        "name": "write_report_section",
        "description": "Write a report section",
        "parameters": {
            "type": "object",
            "properties": {"title": {"type": "string"}},
            "required": ["title"],
        },
    },
}]


class ProviderAdapterTests(unittest.TestCase):
    def settings(self, provider: str) -> Settings:
        return Settings(
            llm_api_key="test-key",
            llm_base_url={
                "openai": "https://api.openai.com/v1",
                "gemini": "https://generativelanguage.googleapis.com/v1beta",
                "anthropic": "https://api.anthropic.com/v1",
                "xai": "https://api.x.ai/v1",
            }[provider],
            llm_model="test-model",
            llm_provider=provider,
        )

    def test_provider_aliases(self) -> None:
        self.assertEqual(normalize_provider("google"), "gemini")
        self.assertEqual(normalize_provider("claude"), "anthropic")
        self.assertEqual(normalize_provider("grok"), "xai")
        self.assertEqual(normalize_provider("openai-compatible"), "openai")

    def test_openai_tool_call_is_normalized(self) -> None:
        provider = OpenAIProvider(self.settings("openai"))
        payload = {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [{
                        "id": "call-1",
                        "function": {
                            "name": "write_report_section",
                            "arguments": json.dumps({"title": "Resumo"}),
                        },
                    }],
                },
            }]
        }
        with patch.object(provider, "_post", return_value=payload):
            response = provider.chat([{"role": "user", "content": "Analyze"}], TOOLS)
        call = response.choices[0].message.tool_calls[0]
        self.assertEqual(call.id, "call-1")
        self.assertEqual(call.function.name, "write_report_section")

    def test_gemini_tool_call_and_result(self) -> None:
        provider = GeminiProvider(self.settings("gemini"))
        payload = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [{
                        "functionCall": {
                            "name": "write_report_section",
                            "args": {"title": "Resumo"},
                        },
                    }],
                },
            }]
        }
        with patch.object(provider, "_post", return_value=payload):
            response = provider.chat([{"role": "user", "content": "Analyze"}], TOOLS)
        call = response.choices[0].message.tool_calls[0]
        self.assertEqual(call.function.name, "write_report_section")
        self.assertEqual(json.loads(call.function.arguments)["title"], "Resumo")

        provider._post = lambda *args, **kwargs: {
            "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "Done"}]}}]
        }
        result = provider.chat([
            {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call-1",
                "function": {"name": "write_report_section", "arguments": "{}"},
            }]},
            {"role": "tool", "tool_call_id": "call-1", "content": "registered"},
        ], TOOLS)
        self.assertEqual(result.choices[0].message.content, "Done")

    def test_anthropic_tool_call_is_normalized(self) -> None:
        provider = AnthropicProvider(self.settings("anthropic"))
        payload = {
            "type": "message",
            "stop_reason": "tool_use",
            "content": [{
                "type": "tool_use",
                "id": "toolu-1",
                "name": "write_report_section",
                "input": {"title": "Resumo"},
            }],
        }
        with patch.object(provider, "_post", return_value=payload):
            response = provider.chat([{"role": "user", "content": "Analyze"}], TOOLS)
        call = response.choices[0].message.tool_calls[0]
        self.assertEqual(call.id, "toolu-1")
        self.assertEqual(call.function.name, "write_report_section")

    def test_xai_uses_openai_compatible_format(self) -> None:
        provider = XAIProvider(self.settings("xai"))
        payload = {
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "Complete", "tool_calls": None},
            }]
        }
        with patch.object(provider, "_post", return_value=payload):
            response = provider.chat([{"role": "user", "content": "Analyze"}], TOOLS)
        self.assertEqual(response.choices[0].message.content, "Complete")

    def test_malformed_openai_response_is_actionable(self) -> None:
        provider = OpenAIProvider(self.settings("openai"))
        with patch.object(provider, "_post", return_value={"choices": []}):
            with self.assertRaisesRegex(LLMError, "no choices"):
                provider.chat([{"role": "user", "content": "Analyze"}])


if __name__ == "__main__":
    unittest.main()
