# Release Notes

## Unreleased

### Added

- Added deterministic document manifests and idempotent configurations API
  publication for complete Analyzer report, appendix, and asset bundles (#97).
- Added the Core AI deterministic assessment engine, including RES findings,
  localized 17-section Markdown reports, evidence appendices, and embedded
  drawsvg/resvg visualizations (#89).
- Added transactional namespace LLM report bundles with
  `llm-<namespace>.md`, `llm-<namespace>_appendix.md`, and
  `llm-<namespace>_assets/`, plus the aggregated `llm-reports.zip` download
  endpoint (#71).
- Added initial PNG rendering of validated LLM visualization specifications
  using drawsvg and resvg-py, with a white background and layout bounds checks
  (#70).
- Added provider-neutral structured visualization specifications for
  architecture, workloads, communication, placement, resources, and composition
  diagrams, with evidence validation and explicit limitations (#69).
- Added OpenAI-compatible, Gemini, Anthropic, and xAI/Grok provider adapters,
  with normalized tool calls and tool results, model discovery and mismatch
  validation, credential-consent enforcement, and provider-specific error
  handling (#62).

### Changed

- Replaced the report-section tool-calling loop with one structured LLM
  enrichment request and a localized deterministic fallback. Raw artifacts and
  Secret values are excluded from the request (#89).
- Removed KubeDiagrams and its container dependencies; namespace topology
  rendering now uses the existing Matplotlib implementation (#70).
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

- Corrected the drawsvg dependency version range so container builds can
  resolve the package.
- Preserved Gemini thought signatures beside `functionCall` parts across tool
  iterations, with unique call IDs per provider instance (#62).
- Corrected OpenShift analysis startup to use the configured LLM provider
  instead of forcing the removed Cursor workflow.
- Excluded internal collection directories, including `_cluster` and
  `_collection-metadata`, from namespace discovery and analysis selection (#60).

### Validation status

- Issue #89: 113 Python tests passed offline with network connections blocked,
  including mocked LLM enrichment, fallback, and anti-stub checks against
  `applications-lab-2`. Real-provider validation was not performed.
- The issue #70 implementation does not yet satisfy all acceptance criteria:
  layout overlap and chart-only inputs, relative image links, failure
  propagation, and comprehensive four-language rendering tests remain open.
- Local regression validation passed: 101 Python tests; the container image
  built successfully and `pip check` reported no broken requirements.
- Gemini end-to-end validation on OpenShift was confirmed successful.
- Local regression validation passed: 51 Python tests and 6 installation-script
  scenarios, including provider isolation and build/rollout failure handling.
- OpenAI-compatible, Anthropic, and xAI/Grok still require real-provider
  end-to-end validation. Mocked tests do not certify those integrations; #62
  remains open.
- Operator configuration of `LLM_TIMEOUT_S` is tracked in
  ShiftWise-AI/kubeoptix-operator#126.
