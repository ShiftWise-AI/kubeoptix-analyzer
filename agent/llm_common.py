"""Shared LLM transport, errors, and normalized responses."""

from __future__ import annotations

import json
import logging
import re
import time
from types import SimpleNamespace
from typing import Any

import httpx

from agent.config import Settings


logger = logging.getLogger("agent.llm")


def sanitize_schema(schema: Any) -> Any:
    if isinstance(schema, list):
        return [sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: sanitize_schema(value)
        for key, value in schema.items()
        if key not in {"$schema", "additionalProperties", "default", "title"}
    }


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
        structured = bool(getattr(self, "_structured_schema", None))
        retries = (
            0 if structured
            else max(0, int(__import__("os").getenv("LLM_RETRIES", "2")))
        )
        last_error: Exception | None = None
        for attempt in range(retries + 1):
            try:
                with httpx.Client(timeout=self.timeout, follow_redirects=not structured) as client:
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
