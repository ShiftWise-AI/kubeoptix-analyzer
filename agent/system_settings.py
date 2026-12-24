"""Load analyzer credentials from the platform System Settings API."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import httpx


@dataclass(frozen=True)
class SystemSettings:
    language: str = ""
    cursor_api_key: str = ""
    cursor_model: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_provider: str = ""
    llm_base_url: str = ""
    llm_consent: bool | None = None
    status: str = ""
    default_extraction_method: str = ""
    llm_provider_cursor: bool = False


def _settings_base_url() -> str | None:
    url = os.getenv("SYSTEM_SETTINGS_URL", "").strip().rstrip("/")
    return url or None


def _is_container_or_ocp() -> bool:
    if os.getenv("KUBERNETES_SERVICE_HOST"):
        return True
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return True
    return False


def _parse_settings(payload: dict) -> SystemSettings:
    provider = str(
        payload.get("llmProvider")
        or payload.get("provider")
        or payload.get("activeProvider")
        or ""
    ).strip()
    return SystemSettings(
        language=str(payload.get("language") or "").strip(),
        cursor_api_key=str(payload.get("cursorApiKey") or "").strip(),
        cursor_model=str(payload.get("cursorModel") or "").strip(),
        llm_api_key=str(payload.get("llmApiKey") or "").strip(),
        llm_model=str(payload.get("llmModel") or "").strip(),
        llm_provider=provider,
        llm_base_url=str(
            payload.get("llmBaseUrl")
            or payload.get("baseUrl")
            or ""
        ).strip(),
        llm_consent=(
            bool(payload["llmConsent"])
            if isinstance(payload.get("llmConsent"), bool)
            else (
                bool(payload["dataSharingConsent"])
                if isinstance(payload.get("dataSharingConsent"), bool)
                else None
            )
        ),
        status=str(payload.get("status") or "").strip().lower(),
        default_extraction_method=str(
            payload.get("defaultExtractionMethod") or ""
        ).strip().lower(),
    )


def _runtime_headers() -> dict[str, str]:
    token = os.getenv("KUBEOPTIX_INTERNAL_RUNTIME_TOKEN", "").strip()
    headers = {"Accept": "application/json"}
    if token:
        headers["X-KubeOptix-Internal-Token"] = token
    return headers


def fetch_runtime_llm(base_url: str) -> SystemSettings | None:
    url = f"{base_url.rstrip('/')}/system-settings/runtime/llm"
    timeout_s = float(os.getenv("SYSTEM_SETTINGS_TIMEOUT_S", "30"))
    try:
        with httpx.Client(follow_redirects=True, timeout=timeout_s) as client:
            response = client.get(url, headers=_runtime_headers())
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            if _is_container_or_ocp():
                raise SettingsLoadError(
                    f"Runtime LLM credentials endpoint denied access "
                    f"(HTTP {exc.response.status_code})"
                ) from exc
        if exc.response.status_code == 404:
            return None
        if _is_container_or_ocp():
            raise SettingsLoadError(
                f"Runtime LLM credentials endpoint failed "
                f"(HTTP {exc.response.status_code})"
            ) from exc
        return None
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        if _is_container_or_ocp():
            raise SettingsLoadError(
                f"Failed to reach runtime LLM credentials endpoint: {exc}"
            ) from exc
        return None
    except json.JSONDecodeError as exc:
        if _is_container_or_ocp():
            raise SettingsLoadError(
                "Invalid JSON from runtime LLM credentials endpoint"
            ) from exc
        return None
    if not isinstance(payload, dict):
        return None
    provider = str(
        payload.get("provider")
        or payload.get("llmProvider")
        or payload.get("activeProvider")
        or ""
    ).strip().lower()
    api_key = str(
        payload.get("apiKey")
        or payload.get("llmApiKey")
        or ""
    ).strip()
    model = str(payload.get("model") or payload.get("llmModel") or "").strip()
    base = str(payload.get("baseUrl") or payload.get("llmBaseUrl") or "").strip()
    consent = (
        bool(payload["llmConsent"])
        if isinstance(payload.get("llmConsent"), bool)
        else (
            bool(payload["dataSharingConsent"])
            if isinstance(payload.get("dataSharingConsent"), bool)
            else None
        )
    )
    return SystemSettings(
        cursor_api_key=api_key if provider == "cursor" else "",
        cursor_model=model if provider == "cursor" else "",
        llm_api_key="" if provider == "cursor" else api_key,
        llm_model="" if provider == "cursor" else model,
        llm_provider=provider,
        llm_base_url=base,
        llm_consent=consent,
        status="active",
        llm_provider_cursor=provider == "cursor",
    )


def fetch_system_settings(base_url: str) -> SystemSettings:
    timeout_s = float(os.getenv("SYSTEM_SETTINGS_TIMEOUT_S", "30"))
    url = f"{base_url.rstrip('/')}/system-settings"
    try:
        with httpx.Client(follow_redirects=True, timeout=timeout_s) as client:
            response = client.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPStatusError as exc:
        if _is_container_or_ocp():
            raise SettingsLoadError(
                f"Failed to load system settings from {url} "
                f"(HTTP {exc.response.status_code})"
            ) from exc
        print(
            f"[agent] Warning: system settings unavailable at {url} "
            f"(HTTP {exc.response.status_code}); using .env fallback."
        )
        return SystemSettings()
    except (httpx.RequestError, httpx.InvalidURL) as exc:
        if _is_container_or_ocp():
            raise SettingsLoadError(
                f"Failed to reach system settings API at {url}: {exc}"
            ) from exc
        print(
            f"[agent] Warning: system settings unreachable at {url} "
            f"({exc}); using .env fallback."
        )
        return SystemSettings()
    except json.JSONDecodeError as exc:
        if _is_container_or_ocp():
            raise SettingsLoadError(f"Invalid JSON from system settings API at {url}") from exc
        print(
            f"[agent] Warning: invalid JSON from system settings at {url}; "
            "using .env fallback."
        )
        return SystemSettings()

    if not isinstance(payload, dict):
        raise SettingsLoadError(f"Unexpected response from system settings API at {url}")

    return _parse_settings(payload)


def apply_system_settings(settings: SystemSettings) -> None:
    os.environ["KUBEOPTIX_RUNTIME_SETTINGS_ACTIVE"] = "true"
    if settings.llm_provider_cursor:
        os.environ.pop("LLM_API_KEY", None)
        os.environ.pop("LLM_MODEL", None)
        os.environ.pop("LLM_PROVIDER", None)
        os.environ.pop("LLM_BASE_URL", None)
        if settings.cursor_api_key:
            os.environ["CURSOR_API_KEY"] = settings.cursor_api_key
        else:
            os.environ.pop("CURSOR_API_KEY", None)
        if settings.cursor_model:
            os.environ["CURSOR_MODEL"] = settings.cursor_model
    elif settings.cursor_api_key:
        os.environ["CURSOR_API_KEY"] = settings.cursor_api_key
    if settings.cursor_model and not settings.llm_provider_cursor:
        os.environ["CURSOR_MODEL"] = settings.cursor_model
    if settings.llm_api_key and not settings.llm_provider_cursor:
        os.environ["LLM_API_KEY"] = settings.llm_api_key
    elif not settings.llm_provider_cursor:
        os.environ.pop("LLM_API_KEY", None)
    if settings.llm_model:
        os.environ["LLM_MODEL"] = settings.llm_model
    elif not settings.llm_provider_cursor:
        os.environ.pop("LLM_MODEL", None)
    if settings.llm_provider:
        os.environ["LLM_PROVIDER"] = settings.llm_provider
    elif not settings.llm_provider_cursor:
        os.environ.pop("LLM_PROVIDER", None)
    if settings.llm_base_url:
        os.environ["LLM_BASE_URL"] = settings.llm_base_url
    elif not settings.llm_provider_cursor:
        os.environ.pop("LLM_BASE_URL", None)
    if settings.llm_consent is not None:
        os.environ["LLM_DATA_CONSENT"] = (
            "true" if settings.llm_consent else "false"
        )


class SettingsLoadError(RuntimeError):
    """Failed to load runtime settings from the platform API."""


def load_runtime_settings() -> bool:
    """Fetch platform settings, including the report language, before analysis."""
    from agent.i18n import UnsupportedLanguageError, set_report_language

    base_url = _settings_base_url()
    if not base_url:
        raise SettingsLoadError(
            "SYSTEM_SETTINGS_URL is required before report generation "
            "so the report language can be read from /system-settings."
        )

    settings = fetch_system_settings(base_url)
    if settings.status and settings.status != "active":
        raise SettingsLoadError(
            f"System settings status is '{settings.status}', expected 'active'."
        )

    try:
        code = set_report_language(settings.language)
    except UnsupportedLanguageError as exc:
        raise SettingsLoadError(str(exc)) from exc
    print(f"[agent] Report language: {code}")

    runtime = fetch_runtime_llm(base_url)
    if runtime is not None:
        if runtime.llm_consent is None:
            runtime = SystemSettings(
                cursor_api_key=runtime.cursor_api_key,
                cursor_model=runtime.cursor_model,
                llm_api_key=runtime.llm_api_key,
                llm_model=runtime.llm_model,
                llm_provider=runtime.llm_provider,
                llm_base_url=runtime.llm_base_url,
                llm_consent=settings.llm_consent,
                status=runtime.status,
                llm_provider_cursor=runtime.llm_provider_cursor,
            )
        settings = runtime

    if not (
        settings.cursor_api_key
        or settings.cursor_model
        or settings.llm_api_key
        or settings.llm_model
        or settings.llm_provider
        or settings.llm_base_url
    ):
        print(
            f"[agent] System settings at {base_url}/system-settings returned no credentials; "
            "using .env fallback."
        )
        return False

    apply_system_settings(settings)
    print(f"[agent] Loaded runtime settings from {base_url}/system-settings")
    if settings.cursor_api_key:
        print(
            f"[agent] Provider: Cursor SDK (model={settings.cursor_model or 'default'})"
        )
    elif settings.llm_api_key:
        provider = settings.llm_provider or "openai"
        print(
            f"[agent] Provider: {provider} "
            f"(model={settings.llm_model or 'default'})"
        )
    return True
