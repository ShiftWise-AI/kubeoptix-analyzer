"""Anthropic Messages and model discovery adapter."""

from __future__ import annotations

import json
from typing import Any

import httpx

from agent.config import Settings
from agent.llm_common import (
    HTTPProvider,
    LLMAuthError,
    LLMError,
    LLMModelMismatchError,
    LLMPermissionError,
    LLMResponseLimitError,
    sanitize_schema,
    _text_response,
    _tool_call,
)


class AnthropicProvider(HTTPProvider):
    provider = "anthropic"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.base_url = settings.llm_base_url.rstrip("/") if settings.llm_base_url else "https://api.anthropic.com/v1"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        system_parts: list[str] = []
        anthropic_messages: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role") or "")
            if role == "system":
                system_parts.append(str(message.get("content") or ""))
                continue
            if role == "tool":
                tool_result = {
                        "type": "tool_result",
                        "tool_use_id": str(message.get("tool_call_id") or ""),
                        "content": str(message.get("content") or ""),
                    }
                if (
                    anthropic_messages
                    and anthropic_messages[-1].get("role") == "user"
                    and isinstance(anthropic_messages[-1].get("content"), list)
                ):
                    anthropic_messages[-1]["content"].append(tool_result)
                else:
                    anthropic_messages.append({
                        "role": "user",
                        "content": [tool_result],
                    })
                continue
            content: list[dict[str, Any]] = []
            if message.get("content"):
                content.append({"type": "text", "text": str(message["content"])})
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raise LLMError("Assistant tool arguments are malformed.") from exc
                content.append({
                    "type": "tool_use",
                    "id": str(call.get("id") or ""),
                    "name": str(function.get("name") or ""),
                    "input": args if isinstance(args, dict) else {},
                })
            anthropic_messages.append({"role": "assistant" if role == "assistant" else "user", "content": content})

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": anthropic_messages,
            "max_tokens": int(__import__("os").getenv("ANTHROPIC_MAX_TOKENS", "4096")),
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        if tools:
            payload["tools"] = [
                {
                    "name": tool["function"]["name"],
                    "description": tool["function"].get("description", ""),
                    "input_schema": sanitize_schema(
                        tool["function"].get("parameters", {"type": "object", "properties": {}})
                    ),
                }
                for tool in tools
                if isinstance(tool.get("function"), dict)
            ]
        result = self._post(
            f"{self.base_url}/messages",
            {
                "x-api-key": self.settings.llm_api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            payload,
        )
        if result.get("type") == "error":
            raise LLMError("Anthropic returned an error response.")
        stop_reason = result.get("stop_reason")
        if stop_reason == "max_tokens":
            raise LLMResponseLimitError("Anthropic response reached the model output limit.")
        content_blocks = result.get("content")
        if not isinstance(content_blocks, list):
            raise LLMError("Anthropic response contained malformed content.")
        text_parts: list[str] = []
        calls: list[Any] = []
        for block in content_blocks:
            if not isinstance(block, dict):
                raise LLMError("Anthropic response contained a malformed content block.")
            if block.get("type") == "text":
                text_parts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                if not block.get("name"):
                    raise LLMError("Anthropic response contained a malformed tool use.")
                calls.append(_tool_call(
                    str(block.get("id") or ""),
                    str(block["name"]),
                    block.get("input") or {},
                ))
        return _text_response("\n".join(text_parts), calls)

    def validate_model(self) -> bool:
        try:
            with httpx.Client(timeout=min(self.timeout, 10), follow_redirects=True) as client:
                response = client.get(
                    f"{self.base_url}/models",
                    headers={
                        "x-api-key": self.settings.llm_api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
            if response.status_code == 401:
                raise LLMAuthError("Anthropic authentication failed (HTTP 401).")
            if response.status_code == 403:
                raise LLMPermissionError("Anthropic rejected model discovery (HTTP 403).")
            if response.status_code >= 400:
                return True
            payload = response.json()
        except (httpx.RequestError, httpx.TimeoutException, json.JSONDecodeError):
            return True
        available = {
            str(item.get("id"))
            for item in payload.get("data", [])
            if isinstance(item, dict) and item.get("id")
        } if isinstance(payload, dict) else set()
        if available and self.model not in available:
            raise LLMModelMismatchError(
                f"Selected model '{self.model}' is not available for this account."
            )
        return True
