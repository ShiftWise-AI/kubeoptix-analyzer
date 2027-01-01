from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

from agent.config import Settings
from agent.llm import (
    AnthropicProvider,
    GeminiProvider,
    LLMAuthError,
    LLMError,
    LLMClient,
    LLMModelMismatchError,
    LLMRateLimitError,
    LLMPermissionError,
    LLMTimeoutError,
    OpenAIProvider,
    XAIProvider,
    _request_error,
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

    def test_provider_modules_import_independently_and_preserve_client_routing(self) -> None:
        for provider, class_name in [
            ("openai", "OpenAIProvider"),
            ("gemini", "GeminiProvider"),
            ("anthropic", "AnthropicProvider"),
            ("xai", "XAIProvider"),
        ]:
            with self.subTest(provider=provider):
                result = subprocess.run(
                    [sys.executable, "-c", f"""
import importlib
import sys

module = importlib.import_module("agent.llm_{provider}")
allowed = {{"agent.llm_common", "agent.llm_{provider}"}}
if "{provider}" == "xai":
    allowed.add("agent.llm_openai")
assert "agent.llm" not in sys.modules
assert not {{
    name for name in sys.modules
    if name.startswith("agent.llm_") and name not in allowed
}}
from agent import llm
from agent.config import Settings
provider_class = getattr(module, "{class_name}")
assert getattr(llm, "{class_name}") is provider_class
client = llm.LLMClient(Settings(
    llm_api_key="test-key",
    llm_base_url="https://provider.example",
    llm_model="test-model",
    llm_provider="{provider}",
))
assert type(client._provider) is provider_class
"""],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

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

    def test_openai_structured_response_preserves_strict_schema(self) -> None:
        from agent.llm_enrichment import SCHEMA

        payload = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        with patch.object(OpenAIProvider, "_post", return_value=payload) as post:
            result = LLMClient(self.settings("openai")).chat_json(
                [{"role": "user", "content": "Analyze"}], SCHEMA,
            )
        self.assertEqual(result, {"ok": True})
        schema = post.call_args.args[2]["response_format"]["json_schema"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertFalse(schema["properties"]["risk_correlations"]["items"]["additionalProperties"])

    def test_structured_request_does_not_retry_provider_failure(self) -> None:
        from agent.llm_enrichment import SCHEMA

        response = httpx.Response(503, request=httpx.Request("POST", "https://example.invalid"))
        with patch("httpx.Client.post", return_value=response) as post:
            with self.assertRaises(LLMError):
                LLMClient(self.settings("openai")).chat_json(
                    [{"role": "user", "content": "Analyze"}], SCHEMA,
                )
        post.assert_called_once()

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

    def test_gemini_thought_signatures_survive_multiple_turns(self) -> None:
        provider = GeminiProvider(self.settings("gemini"))
        messages = [{"role": "user", "content": "Analyze"}]
        call_ids = []
        for key, signature in [
            ("thoughtSignature", "signature-1"),
            ("thought_signature", "signature-2"),
        ]:
            payload = {"candidates": [{"content": {"parts": [{
                "functionCall": {"name": "write_report_section", "args": {}},
                key: signature,
            }]}}]}
            with patch.object(provider, "_post", return_value=payload):
                response = provider.chat(messages, TOOLS)
            call = response.choices[0].message.tool_calls[0]
            call_ids.append(call.id)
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
        self.assertEqual(len(set(call_ids)), 2)
        with patch.object(provider, "_post", return_value={
            "candidates": [{"content": {"parts": [{"text": "Done"}]}}],
        }) as post:
            provider.chat(messages, TOOLS)
        contents = post.call_args.args[2]["contents"]
        for index, signature in [(1, "signature-1"), (3, "signature-2")]:
            part = contents[index]["parts"][0]
            self.assertEqual(part["thoughtSignature"], signature)
            self.assertNotIn("thoughtSignature", part["functionCall"])

    def test_gemini_explicit_thought_signature_overrides_cache(self) -> None:
        for key in ("thought_signature", "thoughtSignature"):
            with self.subTest(key=key):
                provider = GeminiProvider(self.settings("gemini"))
                provider._thought_signatures["call-1"] = "cached"
                with patch.object(provider, "_post", return_value={
                    "candidates": [{"content": {"parts": [{"text": "Done"}]}}],
                }) as post:
                    provider.chat([{"role": "assistant", "tool_calls": [{
                        "id": "call-1",
                        key: "explicit",
                        "function": {"name": "write_report_section", "arguments": "{}"},
                    }]}], TOOLS)
                part = post.call_args.args[2]["contents"][0]["parts"][0]
                self.assertEqual(part["thoughtSignature"], "explicit")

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

    def test_malformed_openai_tool_arguments_are_actionable(self) -> None:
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
                            "arguments": "{bad",
                        },
                    }],
                },
            }]
        }
        with patch.object(provider, "_post", return_value=payload):
            with self.assertRaisesRegex(LLMError, "malformed"):
                provider.chat([{"role": "user", "content": "Analyze"}], TOOLS)

    def test_provider_http_errors_are_explicit(self) -> None:
        cases = [
            (401, LLMAuthError),
            (403, LLMPermissionError),
            (429, LLMRateLimitError),
        ]
        for status, error_type in cases:
            with self.subTest(status=status):
                error = _request_error(httpx.Response(status))
                self.assertIsInstance(error, error_type)

    def test_openai_model_mismatch_is_actionable(self) -> None:
        provider = OpenAIProvider(self.settings("openai"))
        response = httpx.Response(
            200,
            json={"data": [{"id": "another-model"}]},
        )
        client = httpx.Client(transport=httpx.MockTransport(
            lambda request: response
        ))
        with patch("agent.llm.httpx.Client", return_value=client):
            with self.assertRaisesRegex(LLMModelMismatchError, "test-model"):
                provider.validate_model()

    def test_provider_switch_ignores_stale_native_base_url(self) -> None:
        from agent.config import get_settings

        env = {
            "LLM_PROVIDER": "gemini",
            "GEMINI_API_KEY": "test-key",
            "LLM_MODEL": "gemini-test",
            "LLM_BASE_URL": "https://api.openai.com/v1",
        }
        with patch.dict(os.environ, env, clear=True):
            settings = get_settings()
        self.assertEqual(
            settings.llm_base_url,
            "https://generativelanguage.googleapis.com/v1beta",
        )

    def test_http_timeout_is_actionable(self) -> None:
        provider = OpenAIProvider(self.settings("openai"))
        client = MagicMock()
        client.__enter__.return_value = client
        client.__exit__.return_value = False

        def timeout(*args, **kwargs):
            raise httpx.TimeoutException("timeout")

        client.post = timeout
        with (
            patch.dict(os.environ, {"LLM_RETRIES": "0"}),
            patch("agent.llm.httpx.Client", return_value=client),
            self.assertRaisesRegex(LLMTimeoutError, "timed out"),
        ):
            provider.chat([{"role": "user", "content": "Analyze"}])

    def test_http_timeout_default_and_environment_override(self) -> None:
        for env, expected in [({}, 180.0), ({"LLM_TIMEOUT_S": "60"}, 60.0)]:
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                provider = OpenAIProvider(self.settings("openai"))
                with patch("agent.llm.httpx.Client") as client:
                    client.return_value.__enter__.return_value.post.return_value = httpx.Response(
                        200,
                        json={"choices": [{
                            "finish_reason": "stop",
                            "message": {"content": "Done"},
                        }]},
                    )
                    provider.chat([{"role": "user", "content": "Analyze"}])
                self.assertEqual(client.call_args.kwargs["timeout"], expected)


class ProviderEntryPointTests(unittest.TestCase):
    def test_openshift_wrapper_does_not_force_cursor(self) -> None:
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            interpreter = Path(tmp) / "python"
            interpreter.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
            interpreter.chmod(0o755)
            env = dict(os.environ, VENV_DIR=str(Path(tmp) / "venv"), PYTHON_BIN=str(interpreter))
            result = subprocess.run(
                ["bash", str(root / "run-ocp.sh"), "--artifacts", "/tmp/artifacts"],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
        self.assertNotIn("--llm", result.stdout.splitlines())
        self.assertIn("--artifacts", result.stdout.splitlines())

    def test_gemini_is_selected_even_if_cursor_key_is_present(self) -> None:
        from agent.__main__ import main
        from agent.i18n import clear_report_language
        from agent.system_settings import SystemSettings

        self.addCleanup(clear_report_language)
        env = {
            "SYSTEM_SETTINGS_URL": "http://settings.example",
            "CURSOR_API_KEY": "stale-key",
        }
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["agent", "--artifacts", "/tmp/artifacts"]),
            patch(
                "agent.system_settings.fetch_system_settings",
                return_value=SystemSettings(language="pt-br", status="active"),
            ),
            patch(
                "agent.system_settings.fetch_runtime_llm",
                return_value=SystemSettings(
                    llm_provider="gemini", llm_api_key="test-key", llm_model="gemini-test"
                ),
            ),
            patch("agent.__main__._report_stats"),
            patch("agent.agent.run_assessment", return_value=Path("/tmp/report.md")) as run,
        ):
            main()

        self.assertEqual(run.call_args.args[1].llm_provider, "gemini")
        self.assertEqual(run.call_args.args[1].llm_model, "gemini-test")

    def test_cursor_key_alone_is_not_a_supported_credential(self) -> None:
        from agent.config import validate_llm_env

        with patch.dict(os.environ, {"CURSOR_API_KEY": "stale-key"}, clear=True):
            with self.assertRaises(SystemExit):
                validate_llm_env()


if __name__ == "__main__":
    unittest.main()
