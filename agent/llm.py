"""LLM provider selection and backwards-compatible imports."""

from __future__ import annotations

from typing import Any

import httpx

from agent.config import Settings
from agent.llm_anthropic import AnthropicProvider as AnthropicProvider
from agent.llm_common import (
    BaseProvider as BaseProvider,
    HTTPProvider as HTTPProvider,
    LLMAuthError as LLMAuthError,
    LLMError as LLMError,
    LLMModelMismatchError as LLMModelMismatchError,
    LLMPermissionError as LLMPermissionError,
    LLMRateLimitError as LLMRateLimitError,
    LLMResponseLimitError as LLMResponseLimitError,
    LLMTimoutError as LLMTimoutError,
    LLMTimeoutError as LLMTimeoutError,
    _request_error as _request_error,
    _sanitize_error_body as _sanitize_error_body,
    _text_response as _text_response,
    _tool_call as _tool_call,
    httpx_timeout as httpx_timeout,
    logger as logger,
    sanitize_schema as sanitize_schema,
)
from agent.llm_gemini import GeminiProvider as GeminiProvider, _gemini_schema as _gemini_schema
from agent.llm_openai import OpenAIProvider as OpenAIProvider
from agent.llm_xai import XAIProvider as XAIProvider


def normalize_provider(provider: str) -> str:
    value = (provider or "openai").strip().lower().replace("_", "-")
    aliases = {
        "google": "gemini",
        "google-ai": "gemini",
        "claude": "anthropic",
        "grok": "xai",
        "openai-compatible": "openai",
    }
    return aliases.get(value, value)


PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "openai": OpenAIProvider,
    "gemini": GeminiProvider,
    "anthropic": AnthropicProvider,
    "xai": XAIProvider,
}


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        provider = normalize_provider(settings.llm_provider)
        if provider not in PROVIDER_CLASSES:
            raise LLMError(
                f"Unsupported LLM provider '{provider}'. "
                "Supported providers: openai, gemini, anthropic, xai."
            )
        self._provider = PROVIDER_CLASSES[provider](settings)
        self._model = settings.llm_model

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        return self._provider.chat(messages, tools)

    def chat_json(
        self,
        messages: list[dict[str, Any]],
        schema: dict[str, Any],
    ) -> dict[str, Any]:
        import json
        import re
        setattr(self._provider, "_structured_schema", schema)
        response = self._provider.chat(messages, tools=None)
        content = response.choices[0].message.content
        if not isinstance(content, str):
            raise LLMError("Provider returned no structured JSON content.")
        extracted = content.strip()
        fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", extracted, re.DOTALL | re.IGNORECASE)
        if fenced:
            extracted = fenced.group(1).strip()
        else:
            start = extracted.find("{")
            end = extracted.rfind("}")
            if start >= 0 and end > start:
                extracted = extracted[start:end + 1]
        try:
            payload = json.loads(extracted)
        except json.JSONDecodeError as exc:
            raise LLMError(
                f"Provider returned malformed structured JSON: {exc.msg} "
                f"(line {exc.lineno}, column {exc.colno})."
            ) from exc
        if not isinstance(payload, dict):
            raise LLMError("Provider structured JSON must be an object.")
        return payload

    def validate_model(self) -> bool:
        return self._provider.validate_model()
