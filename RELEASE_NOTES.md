# Release Notes

## Unreleased

### In progress

- Added preliminary OpenAI-compatible, Gemini, Anthropic, and xAI provider
  adapters and configuration options. Integration, consent enforcement, model
  validation, and provider error handling require further work before release
  (#62).

### Fixed

- Excluded internal collection directories, including `_cluster` and
  `_collection-metadata`, from namespace discovery and analysis selection (#60).
