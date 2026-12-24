# Release Notes

## Unreleased

### Added

- Added provider-neutral structured visualization specifications for
  architecture, workloads, communication, placement, resources, and composition
  diagrams, with evidence validation and explicit limitations (#69).
- Added OpenAI-compatible, Gemini, Anthropic, and xAI/Grok provider adapters,
  with normalized tool calls and tool results, model discovery and mismatch
  validation, credential-consent enforcement, and provider-specific error
  handling (#62).

### Changed

- Aligned LLM assessments with the Core AI section order and added a linked
  technical appendix with domain sources, available details, and explicit
  evidence limitations (#68).
- Isolated Gemini, OpenAI-compatible, Anthropic, and xAI/Grok adapters into
  provider-specific modules while preserving `agent.llm` imports and client
  selection. xAI continues to reuse the OpenAI-compatible protocol (#62).
- Reduced the initial visualization catalog and `list_visualizations` output
  to figure metadata, keeping image contents out of these LLM messages.
- Increased the default LLM HTTP timeout from 60 to 180 seconds while preserving
  the `LLM_TIMEOUT_S` environment override.
- Updated installation to deploy the build output with `imagePullPolicy: Always`,
  restart the StatefulSet after a successful build, and wait for rollout before
  checking application health.
- Moved runtime provider credential resolution to the protected
  `/system-settings/runtime/llm` contract while preserving legacy
  `/system-settings` compatibility for existing installations.
- Removed the obsolete Cursor SDK assessment workflow.

### Fixed

- Preserved Gemini thought signatures beside `functionCall` parts across tool
  iterations, with unique call IDs per provider instance (#62).
- Corrected OpenShift analysis startup to use the configured LLM provider
  instead of forcing the removed Cursor workflow.
- Excluded internal collection directories, including `_cluster` and
  `_collection-metadata`, from namespace discovery and analysis selection (#60).

### Validation status

- Gemini end-to-end validation on OpenShift was confirmed successful.
- Local regression validation passed: 51 Python tests and 6 installation-script
  scenarios, including provider isolation and build/rollout failure handling.
- OpenAI-compatible, Anthropic, and xAI/Grok still require real-provider
  end-to-end validation. Mocked tests do not certify those integrations; #62
  remains open.
- Operator configuration of `LLM_TIMEOUT_S` is tracked in
  ShiftWise-AI/kubeoptix-operator#126.
