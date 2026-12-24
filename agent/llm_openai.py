"""OpenAI-compatible chat and model discovery adapter."""

from __future__ import annotations

import json
from typing import Any

import httpx

from agent.llm_common import (
    HTTPProvider,
    LLMAuthError,
    LLMError,
    LLMModelMismatchError,
    LLMPermissionError,
    LLMResponseLimitError,
    _text_response,
    _tool_call,
    sanitize_schema,
)


class OpenAIProvider(HTTPProvider):
    provider = "openai"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        structured_schema = getattr(self, "_structured_schema", None)
        if structured_schema:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "assessment_enrichment",
                    "strict": True,
                    "schema": sanitize_schema(structured_schema),
                },
            }
        if tools:
            payload["tools"] = [
                {
                    **tool,
                    "function": {
                        **tool.get("function", {}),
                        "parameters": sanitize_schema(
                            tool.get("function", {}).get(
                                "parameters",
                                {"type": "object", "properties": {}},
                            )
                        ),
                    },
                }
                for tool in tools
            ]
            payload["tool_choice"] = "auto"
        result = self._post(
            url,
            {
                "Authorization": f"Bearer {self.settings.llm_api_key}",
                "Content-Type": "application/json",
            },
            payload,
        )
        choices = result.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMError("OpenAI-compatible response contained no choices.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            raise LLMError("OpenAI-compatible response contained malformed message data.")
        finish_reason = choices[0].get("finish_reason")
        if finish_reason == "length":
            raise LLMResponseLimitError("OpenAI-compatible response reached the model output limit.")
        raw_calls = message.get("tool_calls")
        calls: list[Any] = []
        if isinstance(raw_calls, list):
            for raw_call in raw_calls:
                if not isinstance(raw_call, dict):
                    raise LLMError("OpenAI-compatible response contained a malformed tool call.")
                function = raw_call.get("function")
                if not isinstance(function, dict) or not function.get("name"):
                    raise LLMError("OpenAI-compatible tool call omitted its function name.")
                raw_arguments = function.get("arguments") or "{}"
                if not isinstance(raw_arguments, str):
                    raise LLMError("OpenAI-compatible tool call arguments must be a JSON string.")
                try:
                    parsed_arguments = json.loads(raw_arguments)
                except json.JSONDecodeError as exc:
                    raise LLMError("OpenAI-compatible tool call arguments are malformed.") from exc
                if not isinstance(parsed_arguments, dict):
                    raise LLMError("OpenAI-compatible tool call arguments must be a JSON object.")
                calls.append(
                    _tool_call(
                        str(raw_call.get("id") or ""),
                        str(function["name"]),
                        parsed_arguments,
                    )
                )
        content = message.get("content")
        if content is not None and not isinstance(content, str):
            raise LLMError("OpenAI-compatible response contained malformed text content.")
        return _text_response(content or "", calls)

    def validate_model(self) -> bool:
        url = f"{self.settings.llm_base_url.rstrip('/')}/models"
        try:
            with httpx.Client(timeout=min(self.timeout, 10), follow_redirects=True) as client:
                response = client.get(
                    url,
                    headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                )
            if response.status_code == 401:
                raise LLMAuthError("Provider authentication failed (HTTP 401).")
            if response.status_code == 403:
                raise LLMPermissionError("Provider rejected model discovery (HTTP 403).")
            if response.status_code == 404:
                raise LLMModelMismatchError(
                    f"Selected model '{self.model}' is not available for this account."
                )
            if response.status_code >= 400:
                return True
            payload = response.json()
        except (httpx.RequestError, httpx.TimeoutException):
            return True
        except json.JSONDecodeError:
            return True
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            return True
        available = {
            str(item.get("id"))
            for item in payload["data"]
            if isinstance(item, dict) and item.get("id")
        }
        if available and self.model not in available:
            raise LLMModelMismatchError(
                f"Selected model '{self.model}' is not available for this account."
            )
        return True
