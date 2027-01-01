"""Gemini-specific request mapping and thought-signature preservation."""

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
    _text_response,
    _tool_call,
)


def _gemini_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key in {"$schema", "additionalProperties", "default", "title", "const"}:
            continue
        if key in {"properties", "patternProperties", "definitions", "$defs"} and isinstance(value, dict):
            result[key] = {name: _gemini_schema(item) for name, item in value.items()}
        else:
            result[key] = _gemini_schema(value)
    if "const" in schema:
        result["enum"] = [schema["const"]]
    return result


class GeminiProvider(HTTPProvider):
    provider = "gemini"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._tool_names: dict[str, str] = {}
        self._thought_signatures: dict[str, str] = {}
        self._tool_call_seq: int = 0
        if settings.llm_base_url:
            self.base_url = settings.llm_base_url.rstrip("/")
        else:
            self.base_url = "https://generativelanguage.googleapis.com/v1beta"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        system_parts: list[str] = []
        contents: list[dict[str, Any]] = []
        for message in messages:
            role = str(message.get("role") or "")
            if role == "system":
                system_parts.append(str(message.get("content") or ""))
                continue
            if role == "tool":
                contents.append({
                    "role": "user",
                    "parts": [{
                        "functionResponse": {
                            "name": self._tool_names.get(
                                str(message.get("tool_call_id") or ""),
                                "tool",
                            ),
                            "response": {"result": str(message.get("content") or "")},
                        }
                    }],
                })
                continue
            parts: list[dict[str, Any]] = []
            if message.get("content"):
                parts.append({"text": str(message["content"])})
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                try:
                    args = json.loads(function.get("arguments") or "{}")
                except json.JSONDecodeError as exc:
                    raise LLMError("Assistant tool arguments are malformed.") from exc
                call_id = str(call.get("id") or "")
                call_name = str(function.get("name") or "")
                if call_id:
                    self._tool_names[call_id] = call_name
                part_dict: dict[str, Any] = {
                    "functionCall": {
                        "name": call_name,
                        "args": args if isinstance(args, dict) else {},
                    }
                }
                thought_sig = (
                    call.get("thought_signature")
                    or call.get("thoughtSignature")
                    or self._thought_signatures.get(call_id)
                )
                if thought_sig:
                    part_dict["thoughtSignature"] = thought_sig
                parts.append(part_dict)
            if not parts:
                continue
            contents.append({"role": "model" if role == "assistant" else "user", "parts": parts})

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        if tools:
            declarations = []
            for tool in tools:
                function = tool.get("function", {})
                declarations.append({
                    "name": function.get("name"),
                    "description": function.get("description", ""),
                    "parameters": _gemini_schema(
                        function.get("parameters", {"type": "object", "properties": {}})
                    ),
                })
            payload["tools"] = [{"functionDeclarations": declarations}]
        structured_schema = getattr(self, "_structured_schema", None)
        if structured_schema:
            payload["generationConfig"] = {
                "responseMimeType": "application/json",
                "responseSchema": _gemini_schema(structured_schema),
            }

        url = f"{self.base_url}/models/{self.model}:generateContent"
        result = self._post(
            url,
            {
                "x-goog-api-key": self.settings.llm_api_key,
                "Content-Type": "application/json",
            },
            payload,
        )
        candidates = result.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            if result.get("promptFeedback", {}).get("blockReason"):
                raise LLMPermissionError("Gemini blocked the prompt because of provider safety rules.")
            raise LLMError("Gemini response contained no candidates.")
        candidate = candidates[0]
        if not isinstance(candidate, dict):
            raise LLMError("Gemini response contained malformed candidate data.")
        if candidate.get("finishReason") in {"MAX_TOKENS", "LENGTH"}:
            raise LLMResponseLimitError("Gemini response reached the model output limit.")
        content_data = candidate.get("content")
        if not isinstance(content_data, dict):
            raise LLMError("Gemini response contained malformed content.")
        text_parts: list[str] = []
        calls: list[Any] = []
        for part in content_data.get("parts") or []:
            if not isinstance(part, dict):
                raise LLMError("Gemini response contained a malformed content part.")
            if "text" in part:
                text_parts.append(str(part["text"]))
            if "functionCall" in part:
                call = part["functionCall"]
                if not isinstance(call, dict) or not call.get("name"):
                    raise LLMError("Gemini response contained a malformed function call.")
                thought_sig = part.get("thoughtSignature") or part.get("thought_signature")
                self._tool_call_seq += 1
                call_id = f"gemini-{self._tool_call_seq}"
                if thought_sig:
                    self._thought_signatures[call_id] = str(thought_sig)
                calls.append(_tool_call(
                    call_id,
                    str(call["name"]),
                    call.get("args") or {},
                ))
        return _text_response("\n".join(text_parts), calls)

    def validate_model(self) -> bool:
        url = f"{self.base_url}/models"
        try:
            with httpx.Client(timeout=min(self.timeout, 10), follow_redirects=True) as client:
                response = client.get(url, headers={"x-goog-api-key": self.settings.llm_api_key})
            if response.status_code == 401:
                raise LLMAuthError("Gemini authentication failed (HTTP 401).")
            if response.status_code == 403:
                raise LLMPermissionError("Gemini rejected model discovery (HTTP 403).")
            if response.status_code >= 400:
                return True
            payload = response.json()
        except (httpx.RequestError, httpx.TimeoutException, json.JSONDecodeError):
            return True
        available = {
            str(item.get("name")).rsplit("/", 1)[-1]
            for item in payload.get("models", [])
            if isinstance(item, dict) and item.get("name")
        } if isinstance(payload, dict) else set()
        if available and self.model not in available:
            raise LLMModelMismatchError(
                f"Selected model '{self.model}' is not available for this account."
            )
        return True
