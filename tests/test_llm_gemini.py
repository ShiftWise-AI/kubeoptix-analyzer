from __future__ import annotations

import subprocess
import sys
import unittest
from unittest.mock import patch

from agent.config import Settings
from agent.llm import AnthropicProvider, LLMClient, LLMError, OpenAIProvider, XAIProvider
from agent.llm_gemini import GeminiProvider


class GeminiIsolationTests(unittest.TestCase):
    def test_other_provider_failures_do_not_change_gemini_tool_history(self) -> None:
        client = LLMClient(Settings(
            llm_api_key="test-key",
            llm_base_url="https://generativelanguage.googleapis.com/v1beta",
            llm_model="gemini-test",
            llm_provider="google",
        ))
        messages = [{"role": "user", "content": "Analyze"}]
        tool = {"type": "function", "function": {
            "name": "write_report_section",
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": {"title": {"type": "string", "default": "Report"}},
            },
        }}
        response = {"candidates": [{"content": {"parts": [{
            "functionCall": {"name": "write_report_section", "args": {"title": "Report"}},
            "thoughtSignature": "gemini-signature",
        }]}}]}
        with patch.object(GeminiProvider, "_post", return_value=response) as post:
            call = client.chat(messages, [tool]).choices[0].message.tool_calls[0]
        parameters = post.call_args.args[2]["tools"][0]["functionDeclarations"][0]["parameters"]
        self.assertEqual(parameters, {
            "type": "object",
            "properties": {"title": {"type": "string"}},
        })
        for provider_class in (OpenAIProvider, AnthropicProvider, XAIProvider):
            with self.subTest(provider=provider_class.provider):
                other = LLMClient(Settings(
                    llm_api_key="other-key",
                    llm_base_url="https://provider.example",
                    llm_model="other-model",
                    llm_provider=provider_class.provider,
                ))
                with patch.object(
                    provider_class, "_post", side_effect=LLMError("Provider failed"),
                ), self.assertRaisesRegex(LLMError, "Provider failed"):
                    other.chat([{"role": "user", "content": "Validate"}])
        messages.extend([
            {"role": "assistant", "tool_calls": [{
                "id": call.id,
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }]},
            {"role": "tool", "tool_call_id": call.id, "content": "registered"},
        ])
        with patch.object(GeminiProvider, "_post", return_value={
            "candidates": [{"content": {"parts": [{"text": "Done"}]}}],
        }) as post:
            result = client.chat(messages, [tool])
        contents = post.call_args.args[2]["contents"]
        self.assertEqual(contents[1]["parts"][0], {
            "functionCall": {"name": "write_report_section", "args": {"title": "Report"}},
            "thoughtSignature": "gemini-signature",
        })
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], call.function.name)
        self.assertEqual(result.choices[0].message.content, "Done")

    def test_gemini_instances_do_not_share_thought_signatures(self) -> None:
        settings = Settings(
            llm_api_key="test-key", llm_base_url="", llm_model="gemini-test", llm_provider="gemini",
        )
        providers = [GeminiProvider(settings), GeminiProvider(settings)]
        for provider, signature in zip(providers, ("signature-a", "signature-b")):
            with patch.object(provider, "_post", return_value={
                "candidates": [{"content": {"parts": [{
                    "functionCall": {"name": "write_report_section", "args": {}},
                    "thoughtSignature": signature,
                }]}}],
            }):
                call = provider.chat([{"role": "user", "content": "Analyze"}]).choices[0].message.tool_calls[0]
            with patch.object(provider, "_post", return_value={
                "candidates": [{"content": {"parts": [{"text": "Done"}]}}],
            }) as post:
                provider.chat([{"role": "assistant", "tool_calls": [{
                    "id": call.id,
                    "function": {"name": call.function.name, "arguments": call.function.arguments},
                }]}])
            part = post.call_args.args[2]["contents"][0]["parts"][0]
            self.assertEqual(part["thoughtSignature"], signature)
        self.assertNotEqual(providers[0]._thought_signatures, providers[1]._thought_signatures)

    def test_gemini_module_import_does_not_load_other_adapters(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", (
                "import sys; import agent.llm_gemini; "
                "assert 'agent.llm' not in sys.modules; "
                "from agent.llm import GeminiProvider; "
                "assert GeminiProvider is agent.llm_gemini.GeminiProvider"
            )],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
