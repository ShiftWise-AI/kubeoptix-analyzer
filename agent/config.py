"""Agent configuration via environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# Load .env from the project root, if it exists.
_ROOT = Path(__file__).resolve().parent.parent
_ENV_FILE = _ROOT / ".env"
load_dotenv(_ENV_FILE)


@dataclass(frozen=True)
class Settings:
    llm_api_key: str
    llm_base_url: str
    llm_model: str
    llm_provider: str = "openai"
    max_iterations: int = 20
    max_file_chars: int = 20_000
    llm_consent: bool = True


def validate_llm_env() -> None:
    consent = os.getenv("LLM_DATA_CONSENT", "").strip().lower()
    if consent in {"0", "false", "no", "off", "denied"}:
        raise SystemExit(
            "LLM analysis is disabled by the data-sharing consent setting "
            "(LLM_DATA_CONSENT=false)."
        )

    cursor_key = os.getenv("CURSOR_API_KEY", "").strip()
    llm_key = os.getenv("LLM_API_KEY", "").strip()
    provider_keys = (
        os.getenv("GEMINI_API_KEY", "").strip(),
        os.getenv("GOOGLE_API_KEY", "").strip(),
        os.getenv("ANTHROPIC_API_KEY", "").strip(),
        os.getenv("XAI_API_KEY", "").strip(),
    )

    if cursor_key or llm_key or any(provider_keys):
        return

    raise SystemExit(
        "Assessment requires credentials from the system settings API or .env. "
        "Configure SYSTEM_SETTINGS_URL (OpenShift) or set one of:\n"
        "- CURSOR_API_KEY (Cursor SDK)\n"
        "- LLM_API_KEY (OpenAI-compatible API)\n"
        "- GEMINI_API_KEY, ANTHROPIC_API_KEY, or XAI_API_KEY\n"
        "See .env.example for the expected format."
    )


def get_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower()
    provider_alias = provider.replace("_", "-")
    normalized_provider = {
        "google": "gemini",
        "google-ai": "gemini",
        "claude": "anthropic",
        "grok": "xai",
        "openai-compatible": "openai",
    }.get(provider_alias, provider_alias)
    provider_alias = normalized_provider
    provider_key_names = {
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "xai": ("XAI_API_KEY",),
    }
    api_key = os.getenv("LLM_API_KEY", "").strip()
    for key_name in provider_key_names.get(provider_alias, ()):
        api_key = api_key or os.getenv(key_name, "").strip()
    if not api_key:
        raise SystemExit(
            "Provider API key is not set. Configure it via system settings or in .env "
            "(see .env.example)."
        )

    consent = os.getenv("LLM_DATA_CONSENT", "").strip().lower()
    if consent in {"0", "false", "no", "off", "denied"}:
        raise SystemExit(
            "LLM analysis is disabled by the data-sharing consent setting "
            "(LLM_DATA_CONSENT=false)."
        )

    default_urls = {
        "gemini": "https://generativelanguage.googleapis.com/v1beta",
        "google": "https://generativelanguage.googleapis.com/v1beta",
        "anthropic": "https://api.anthropic.com/v1",
        "claude": "https://api.anthropic.com/v1",
        "xai": "https://api.x.ai/v1",
        "grok": "https://api.x.ai/v1",
    }
    default_url = default_urls.get(provider_alias, "https://api.openai.com/v1")
    default_models = {
        "gemini": "gemini-2.0-flash",
        "google": "gemini-2.0-flash",
        "anthropic": "claude-3-5-sonnet-latest",
        "claude": "claude-3-5-sonnet-latest",
        "xai": "grok-2-latest",
        "grok": "grok-2-latest",
        "openai": "gpt-4o-mini",
    }
    configured_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    if provider_alias in {"gemini", "anthropic", "xai"}:
        base_url = default_url
    else:
        base_url = configured_url or default_url
    return Settings(
        llm_api_key=api_key,
        llm_base_url=base_url,
        llm_model=os.getenv(
            "LLM_MODEL",
            default_models.get(provider_alias, "gpt-4o-mini"),
        ),
        llm_provider=provider_alias,
        max_iterations=int(os.getenv("AGENT_MAX_ITERATIONS", "20")),
        max_file_chars=int(os.getenv("AGENT_MAX_FILE_CHARS", "20000")),
        llm_consent=consent not in {"0", "false", "no", "off", "denied"},
    )
