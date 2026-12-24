"""LLM provider boundary and tool-call adapters."""

from __future__ import annotations

import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any

import httpx

from agent.config import Settings


logger = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLMAuthError(LLMError):
    pass


class LLMPermissionError(LLMError):
    pass


class LLMRateLimitError(LLMError):
    pass


class LLMTimoutError(LLMError):
    pass


LLMTimeoutError = LLMTimoutError


class LLMResponseLimitError(LLMError):
    pass


class LLMModelMismatchError(LLMError):
    pass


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


def _text_response(content: str, tool_calls: list[Any] | None = None) -> Any:
    message = SimpleNamespace(
        content=content,
        tool_calls=tool_calls or [],
    )
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _tool_call(call_id: str, name: str, arguments: Any) -> Any:
    if isinstance(arguments, str):
        raw_arguments = arguments
    else:
        raw_arguments = json.dumps(arguments, ensure_ascii=False)
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=raw_arguments),
    )


class BaseProvider:
    provider = "openai"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model = settings.llm_model
        self.timeout = float(httpx_timeout())

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        raise NotImplementedError

    def validate_model(self) -> bool:
        return True


def httpx_timeout() -> str:
    import os
    return os.getenv("LLM_TIMEOUT_S", "180")


def _sanitize_error_body(
    response: httpx.Response, api_key: str | None = None, limit: int = 800
) -> str:
    sensitive = re.compile(r"(?i)^(?:.*[-_])?(?:key|api[-_]?key|token|authorization)$")
    assignment = re.compile(
        r"""(?i)(\b(?:key|api[-_]?key|token|authorization)\b["']?\s*[:=]\s*)"""
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|(?:bearer|basic)\s+[^\s,;}&]+|[^\s,;}&]+)"""
    )
    secrets = [api_key] if api_key else []
    if api_key and api_key.lower().startswith(("bearer ", "basic ")):
        parts = api_key.split(None, 1)
        if len(parts) == 2:
            secrets.append(parts[1])

    def sanitize(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                sanitize(key): "[REDACTED]" if sensitive.match(str(key)) else sanitize(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[REDACTED]")
            return assignment.sub(r"\1[REDACTED]", value)
        return value

    try:
        body = response.json()
    except (ValueError, UnicodeDecodeError):
        body = response.text
    sanitized = sanitize(body)
    if not isinstance(sanitized, str):
        sanitized = json.dumps(sanitized, ensure_ascii=False)
    return sanitized[:max(0, limit)]


def _request_error(response: httpx.Response, api_key: str | None = None) -> LLMError:
    status = response.status_code
    if status in (401, 403):
        if status == 401:
            return LLMAuthError("Provider authentication failed (HTTP 401).")
        return LLMPermissionError("Provider rejected the request (HTTP 403).")
    if status == 429:
        return LLMRateLimitError("Provider rate limit exceeded (HTTP 429).")
    if status == 400:
        detail = _sanitize_error_body(response, api_key)
        logger.error("Provider rejected the request (HTTP 400). Detail: %s", detail)
        return LLMError(
            f"Provider rejected the request (HTTP 400). Check the model and payload. Detail: {detail}"
        )
    if status in (408, 409) or status >= 500:
        return LLMError(f"Provider request failed with retryable HTTP {status}.")
    return LLMError(f"Provider request failed with HTTP {status}.")


class HTTPProvider(BaseProvider):
    def _post(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        retries = max(0, int(__import__("os").getenv("LLM_RETRIES", "2")))
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                with httpx.Client(timeout=self.timeout, follow_redirects=True) as client:
                    response = client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException as exc:
                last_error = LLMTimoutError("Provider request timed out.")
                if attempt >= retries:
                    raise last_error from exc
            except httpx.RequestError as exc:
                last_error = LLMError("Unable to reach the configured provider.")
                if attempt >= retries:
                    raise last_error from exc
            else:
                if response.status_code >= 400:
                    error = _request_error(
                        response, headers.get("x-goog-api-key") or headers.get("Authorization")
                    )
                    if isinstance(error, LLMError) and response.status_code in (408, 409, 429) or response.status_code >= 500:
                        last_error = error
                        if attempt < retries:
                            time.sleep(min(2 ** attempt, 4))
                            continue
                    raise error
                try:
                    result = response.json()
                except json.JSONDecodeError as exc:
                    raise LLMError("Provider returned malformed JSON.") from exc
                if not isinstance(result, dict):
                    raise LLMError("Provider returned an unexpected response.")
                return result
            if attempt < retries:
                time.sleep(min(2 ** attempt, 4))
        if last_error:
            raise last_error
        raise LLMError("Provider request failed.")


class OpenAIProvider(HTTPProvider):
    provider = "openai"

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> Any:
        url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            payload["tools"] = tools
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


def _gemini_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {}
    for key, value in schema.items():
        if key in {"$schema", "additionalProperties", "default", "title"}:
            continue
        if key in {"properties", "patternProperties", "definitions", "$defs"} and isinstance(value, dict):
            result[key] = {name: _gemini_schema(item) for name, item in value.items()}
        else:
            result[key] = _gemini_schema(value)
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
                    "input_schema": tool["function"].get("parameters", {"type": "object", "properties": {}}),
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


class XAIProvider(OpenAIProvider):
    provider = "xai"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        if not settings.llm_base_url or "api.openai.com" in settings.llm_base_url:
            self.settings = Settings(
                llm_api_key=settings.llm_api_key,
                llm_base_url="https://api.x.ai/v1",
                llm_model=settings.llm_model,
                llm_provider="xai",
                max_iterations=settings.max_iterations,
                max_file_chars=settings.max_file_chars,
                llm_consent=settings.llm_consent,
            )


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

    def validate_model(self) -> bool:
        return self._provider.validate_model()
