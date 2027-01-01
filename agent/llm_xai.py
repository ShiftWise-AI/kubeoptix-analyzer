"""xAI configuration for the OpenAI-compatible protocol."""

from __future__ import annotations

from agent.config import Settings
from agent.llm_openai import OpenAIProvider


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
