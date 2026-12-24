# Release Notes

## Unreleased

### Added

- Added OpenAI-compatible, Gemini, Anthropic, and xAI/Grok provider adapters,
  with normalized tool calls and tool results, model discovery and mismatch
  validation, credential-consent enforcement, and provider-specific error
  handling (#62).

### Changed

- Moved runtime provider credential resolution to the protected
  `/system-settings/runtime/llm` contract while preserving legacy
  `/system-settings` compatibility for existing installations.
- Removed the obsolete Cursor SDK assessment workflow.

### Fixed

- Corrected OpenShift analysis startup to use the configured LLM provider
  instead of forcing the removed Cursor workflow.
- Excluded internal collection directories, including `_cluster` and
  `_collection-metadata`, from namespace discovery and analysis selection (#60).
