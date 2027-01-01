# KubeOptix Analyzer

> **One-line elevator pitch:** Turn previously collected Kubernetes and OpenShift artifacts into Markdown assessments, visualizations, and remediation guidance.

[![CI](https://img.shields.io/github/actions/workflow/status/ShiftWise-AI/kubeoptix-analyzer/ci-release.yml?branch=main&style=flat-square)](https://github.com/ShiftWise-AI/kubeoptix-analyzer/actions)
[![Release](https://img.shields.io/github/v/release/ShiftWise-AI/kubeoptix-analyzer?style=flat-square)](https://github.com/ShiftWise-AI/kubeoptix-analyzer/releases)
[![License](https://img.shields.io/github/license/ShiftWise-AI/kubeoptix-analyzer?style=flat-square)](LICENSE)
![Python 3.12 CI](https://img.shields.io/badge/Python-CI%203.12-3776AB?style=flat-square&logo=python&logoColor=white)

**Project status:** Active development.

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Architecture & Ecosystem Role](#architecture--ecosystem-role)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Usage & Examples](#usage--examples)
- [Development & Testing](#development--testing)
- [Contributing](#contributing)
- [Security](#security)
- [License](#license)

## Overview

`kubeoptix-analyzer` is an OpenShift and Kubernetes assessment tool that reads previously collected workload artifacts, inspects their configuration and runtime metadata, and produces a Markdown report with findings, risks, visualizations, and suggested remediation actions.

The project is designed for artifact-based analysis rather than live cluster mutation. It does not query or modify a cluster during analysis. It expects pre-collected manifests, logs, and worker-node inventory to already exist in a structured directory before execution. The analyzer then reviews workloads, services, routes, ConfigMaps, operators, resource sizing, and observability data to identify configuration and reliability issues.

The application has two entry points:

- a CLI (`python -m agent`) for local or batch analysis;
- an HTTP service (`api.py`) for OpenShift integrations and progress polling.

Both entry points invoke the same report-generation pipeline. The API runs one namespace at a time in sequence and writes one Markdown report per namespace.

## Production Producer Decision

The Analyzer remains an active document producer. Its CLI and HTTP API are still
maintained, released, and deployed by the Helm chart, and the production
pipeline writes namespaced report, appendix, and asset bundles consumed by the
platform. The document-versioning integration is therefore implemented rather
than treated as a legacy-only migration.

## Key Features

- Parses Kubernetes and OpenShift YAML manifests from collected artifacts.
- Evaluates workloads, services, routes, ConfigMaps, and operators for configuration risk.
- Reviews CPU and memory requests/limits, HPA signals, and node capacity.
- Identifies missing readiness/liveness probes, insecure routes, and common misconfigurations.
- Scans logs for error patterns and observability gaps.
- Generates PNG visualizations and embeds them into the Markdown report.
- Renders and embeds deterministic drawsvg/resvg PNG visualizations in their report sections.
- Produces a Markdown assessment report for a namespace or for all discovered namespaces.
- Runs as a CLI or through an HTTP API in a containerized OpenShift deployment.

## Architecture & Ecosystem Role

Analyzer consumes artifacts collected by [KubeOptix Harvester](https://github.com/ShiftWise-AI/kubeoptix-harvester). Its CLI and HTTP API invoke the same report-generation pipeline. External providers are selected with `LLM_PROVIDER`; supported values are `openai`, `gemini`, `anthropic`, and `xai` (`grok` and provider aliases are also accepted).

```text
Collected artifacts
  |
  v
Layout discovery and YAML/log inspection
  |
  v
Deterministic Core-AI analysis + one structured LLM enrichment
  |
  v
Markdown report with embedded PNGs
```

```mermaid
flowchart LR
    Harvester[KubeOptix Harvester] --> Artifacts[Collected manifests, logs, and node data]
    Artifacts --> Analyzer[KubeOptix Analyzer]
    CLI[CLI] --> Analyzer
    API[HTTP API] --> Analyzer
    Analyzer --> Providers[OpenAI, Gemini, Anthropic, or xAI/Grok provider]
    Analyzer --> Reports[Markdown reports and PNG visualizations]
    Reports --> Dashboard[KubeOptix Dashboard]
```

### Technology Stack

- Python assessment logic and HTTP API.
- Kubernetes/OpenShift manifest and log analysis.
- Helm and OCI containers for deployment.

### Project Structure

```text
.
├── agent/                    # Analysis logic, CLI, prompts, and tools
├── helm/kubeoptix-analyzer/  # OpenShift Helm chart
├── tests/                    # Automated tests
├── api.py                    # HTTP API
├── Containerfile
├── run.sh
├── run-ocp.sh
└── requirements.txt
```

## Prerequisites

- Python 3.12 or later and Bash.
- A prepared artifact directory containing collected manifests, logs, and node data.
- An LLM provider credential for LLM-assisted report generation.
- Helm 3 for deployment; `oc` and a cluster login for the OpenShift installation helper.

## Quick Start

```bash
git clone https://github.com/ShiftWise-AI/kubeoptix-analyzer.git
cd kubeoptix-analyzer
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

Configure one provider in `.env`, place collected artifacts under `data/assessment`, and run:

```bash
python -m agent --artifacts ./data/assessment --report ./data/reports/assessment.md
```

The project analyzes files; it does not collect data from or modify a live cluster.

## Configuration

In OpenShift, runtime credentials are loaded from the platform API:

- `GET {SYSTEM_SETTINGS_URL}/system-settings` for language and status;
- `GET {SYSTEM_SETTINGS_URL}/system-settings/runtime/llm` for the active provider,
  model, optional base URL, and credential.

The runtime endpoint is controlled by `X-KubeOptix-Internal-Token` when
`KUBEOPTIX_INTERNAL_RUNTIME_TOKEN` is configured. General settings responses
must not be used to obtain provider secrets. The legacy `/system-settings`
fields remain a local-development compatibility fallback.

For local development, copy `.env.example` to `.env` and configure one provider:

```dotenv
SYSTEM_SETTINGS_URL=http://localhost:8000

# OpenAI-compatible provider
LLM_API_KEY=
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o-mini
LLM_PROVIDER=openai

# Gemini
# LLM_PROVIDER=gemini
# GEMINI_API_KEY=
# LLM_MODEL=gemini-2.0-flash

# Anthropic
# LLM_PROVIDER=anthropic
# ANTHROPIC_API_KEY=
# LLM_MODEL=claude-3-5-sonnet-latest

# xAI/Grok
# LLM_PROVIDER=xai
# XAI_API_KEY=
# LLM_MODEL=grok-2-latest
```

`SYSTEM_SETTINGS_URL` points to a service exposing `GET /system-settings`. The analyzer reads language and status from this endpoint and provider credentials from the runtime endpoint. When the URL is configured locally but unavailable, the application warns and falls back to `.env`. In a container or OpenShift, an unreachable or missing system-settings service stops startup rather than silently continuing.

The API propagates the validated report-language context from `/run` to its
assessment worker, including Markdown postprocessing. Missing or unsupported
languages remain errors; no default language is substituted.

When an external provider is selected, the analysis sends selected
artifact content to that provider to generate the report. Set
`LLM_DATA_CONSENT=false` to stop external analysis. Provider keys,
raw provider responses, and artifact bodies are not written to application logs.

The following runtime variables are also supported:

| Variable | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `SYSTEM_SETTINGS_URL` | No | `http://localhost:8000` in `.env.example` | Base URL for the system-settings API |
| `LLM_API_KEY` | For compatible API | — | OpenAI-compatible API credential |
| `LLM_BASE_URL` | No | `https://api.openai.com/v1` | OpenAI-compatible API base URL |
| `LLM_MODEL` | No | `gpt-4o-mini` | OpenAI-compatible model identifier |
| `LLM_PROVIDER` | No | `openai` | `openai`, `gemini`, `anthropic`, or `xai` |
| `GEMINI_API_KEY` | For Gemini | — | Gemini/Google provider credential |
| `ANTHROPIC_API_KEY` | For Anthropic | — | Anthropic provider credential |
| `XAI_API_KEY` | For xAI/Grok | — | xAI provider credential |
| `LLM_DATA_CONSENT` | No | `true` | Set to `false` to disable sending artifacts to an external LLM |
`KUBEOPTIX_INTERNAL_RUNTIME_TOKEN` | For protected runtime settings | — | Internal token sent to `/system-settings/runtime/llm` |
| `KUBEOPTIX_API_HOST` | No | `0.0.0.0` | HTTP bind address |
| `KUBEOPTIX_API_PORT` | No | `8000` | HTTP port |
| `KUBEOPTIX_RUN_SCRIPT` | No | `run-ocp.sh` | Script invoked by the API for each namespace |
| `KUBEOPTIX_API_TIMEOUT_S` | No | `7200` | Per-namespace execution timeout |
| `KUBEOPTIX_LOG_LEVEL` | No | `DEBUG` | Application logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) |
| `KUBEOPTIX_PROGRESS_WINDOW_S` | No | `18` | Estimated progress window for each phase |
| `SYSTEM_SETTINGS_TIMEOUT_S` | No | `30` | System Settings API timeout |

### LLM provider capabilities and data handling

The configured provider receives one structured request containing aggregate
the namespace, aggregate counts and deterministic finding identifiers, categories, rule IDs, severities, and
anonymized workload IDs; raw artifacts and Secret values are not sent.
Enable LLM-assisted analysis only after the required consent or
data-handling approval. Provider credentials are read from the System Settings
runtime contract or environment variables and are never printed by application
logs. Logs do not include request bodies, provider responses, or artifact contents.

| Provider | Tool calling | Native HTTP format | Model discovery | Typical limits |
| :--- | :--- | :--- | :--- | :--- |
| OpenAI / compatible | Supported | Chat Completions | `/models` where supported | Provider output limits and rate limits |
| Gemini | Supported | `generateContent` function calls | `/models` | Safety blocks and response-token limits |
| Anthropic | Supported | Messages tool use | `/models` where supported | `max_tokens`, rate limits, and permissions |
| xAI / Grok | Supported | OpenAI-compatible Chat Completions | `/models` where supported | Provider output limits and rate limits |

`list_visualizations` and the initial visualization catalog contain only figure
metadata (ID, filename, relative path, size, dimensions, and status), never image
contents. Pre-generated PNGs are embedded during report finalization.

`LLM_TIMEOUT_S` defaults to 180 seconds and `LLM_RETRIES` defaults to 2 retries
for retryable timeouts, rate limits, and server failures. Authentication,
permission, malformed-response, selected-model mismatch, and response-limit
errors stop with an actionable provider-specific message. Manual model IDs remain
supported; account-aware discovery is used when the provider exposes it.

Each provider has its own module: `agent/llm_gemini.py`, `agent/llm_openai.py`,
`agent/llm_anthropic.py`, and `agent/llm_xai.py`. Gemini's payload mapping, schema
conversion, model discovery, and thought signatures remain isolated.
Gemini converts JSON Schema `const` constraints to single-value `enum` constraints
recursively before sending tool declarations, without modifying other providers' schemas.
`agent/llm.py` retains compatible imports and provider selection;
`agent/llm_common.py` contains only shared transport, errors, and response helpers.
xAI preserves its existing reuse of the OpenAI-compatible adapter, so changes to
that adapter require both OpenAI and xAI checks. Changes to shared transport
require regression validation for all providers.

Run the isolated Gemini regression checks with
`python3 -m pytest -q tests/test_llm_gemini.py tests/test_llm_providers.py -k gemini`.
Run all adapter checks with
`python3 -m pytest -q tests/test_llm_gemini.py tests/test_llm_providers.py`.

### Debugging report generation

Debug logging is enabled by default in the CLI, container, and Helm chart.
The API streams each namespace process's stdout/stderr to the pod logs while
preserving captured output, and logs a heartbeat every 30 seconds at `DEBUG`.
Stage logs identify visualization generation, LLM requests, Markdown finalization,
process exit codes, and timeouts. Exceptions include tracebacks.
SDK/HTTP request-body debug logging is not enabled; application logs do not add
credentials, prompts, or artifact contents.

After deployment, follow the analyzer pod logs and poll progress:

```bash
oc logs -n shiftwise-ai <analyzer-pod> -f --timestamps
oc port-forward -n shiftwise-ai service/analyzer-api 8000:8000
# In another terminal:
curl -fsS http://localhost:8000/analysis/status
curl -fsS http://localhost:8000/reports/files
```

To reduce verbosity after diagnosis, deploy with
`--set env.KUBEOPTIX_LOG_LEVEL=INFO`.

The Helm chart exposes runtime configuration through `values.yaml`:

- `build.enabled` and `build.git.*` for the OpenShift image build
- `systemSettings.url` for the platform System Settings API base URL
- `service.api.*` for the Service definition
- `persistence.*` for storage configuration
- `resources.*` for CPU and memory requests/limits
- `podEnv.*` for environment variables in the workload

The API runtime directories are fixed:

- assessment input: `data/assessment` relative to the application root (in the container, `/app/data/assessment`);
- report output: `/app/data/reports`.

The Helm persistence volume is mounted at `/app/data`, so it must contain the assessment folders and should be enabled when reports or collected artifacts must survive pod replacement.

## Usage & Examples

### Artifact Layout

The API discovers namespace directories below `data/assessment`, excluding the reserved `worknodes/` directory. The CLI accepts either a directory containing one namespace or a directory containing multiple namespaces.

Canonical layout:

```text
data/assessment/
├── worknodes/                         # Optional worker-node YAML/inventory
└── my-namespace/
  ├── resources/
  │   ├── deployments.apps/
  │   ├── services/
  │   ├── routes.route.openshift.io/
  │   ├── configmaps/
  │   ├── pods/
  │   ├── horizontalpodautoscalers.autoscaling/
  │   ├── clusterserviceversions.operators.coreos.com/
  │   ├── subscriptions.operators.coreos.com/
  │   └── packagemanifests.packages.operators.coreos.com/
  └── pods-logs/                     # .log and .txt files
```

The analyzer also supports the legacy `apps/<application>/<resource-type>/` layout and `pod-logs/`. YAML files are deduplicated when both layouts contain the same Kubernetes object. If no recognizable namespace subdirectory exists, the CLI treats the input directory itself as one namespace.

### Installation

Install dependencies for local execution:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Deploy to OpenShift with the existing Helm chart:

```bash
helm upgrade --install kubeoptix-analyzer ./helm/kubeoptix-analyzer \
  --namespace shiftwise-ai \
  --create-namespace \
  -f ./helm/kubeoptix-analyzer/values.example.yaml
```

The repository also ships with an installer helper:

```bash
./install.sh -f ./helm/kubeoptix-analyzer/values.example.yaml
```

`install.sh` requires both `helm` and `oc`, an authenticated OpenShift session, an existing `shiftwise-ai` namespace (or the namespace selected through the script environment), and a values file. By default it performs two phases: it deploys the `BuildConfig`/`ImageStream`, starts a binary build from the local workspace, then deploys the `StatefulSet` and checks `/health` through the Service. Git source settings are passed to Helm, but local binary build mode is enabled by default (`BUILD_FROM_LOCAL=true`).

### Helm Configuration

The chart name is `kubeoptix-analyzer` and it deploys the application on OpenShift by creating the following primary resources:

- `StatefulSet` for the analyzer runtime
- `Service` for the API endpoint
- `ImageStream` and `BuildConfig` when build automation is enabled
- optional `Secret` creation for runtime environment variables
- optional persistent storage when `persistence.enabled` is set

Key values in the chart include:

```yaml
deploy:
  enabled: true

service:
  api:
    enabled: true
    name: analyzer-api
    type: ClusterIP
    port: 8000
    targetPort: 8000

build:
  enabled: true
  registryHost: image-registry.openshift-image-registry.svc:5000
  imageStreamName: ""
  outputTag: latest
  containerfilePath: Containerfile
  git:
    uri: ""
    ref: main
    sourceSecret: ""

systemSettings:
  url: "http://configurations-api:8000"

env:
  LLM_BASE_URL: https://api.openai.com/v1
```

`install.sh` also supports post-install cleanup options for orphaned OpenShift resources. Those are optional and can be disabled or restricted with environment variables such as `POST_INSTALL_CLEANUP`, `CLEANUP_DRY_RUN`, and `CLEANUP_TARGET_KINDS`.

### Running Locally

The local execution path is driven by the project scripts:

```bash
./run.sh --help
./run.sh --artifacts ./data/assessment --report ./data/reports
```

The report argument can be either a Markdown file or an output directory. If omitted, the default is `<artifacts>/assessment-report.md`. `run.sh` creates `.venv` when needed and installs `requirements.txt` on every invocation; use `python -m agent` directly when dependencies are already installed.

The analyzer expects a prepared artifact tree similar to:

```text
<artifacts>/
  worknodes/
  <namespace>/
    resources/
    pods-logs/
```

The LLM assessment writes the selected report and a separate `<report>_appendix.md`
alongside it. The main report links to technical sources and domain details in the
appendix, which links back to the corresponding sections. Runtime usage, certificate
assessment, observed placement, and actual redistribution are not inferred from
missing data. Local analysis without an LLM retains its existing single-report format.

### HTTP API

Start the service locally with:

```bash
python api.py
```

The service listens on `http://0.0.0.0:8000` by default. It exposes:

| Method | Endpoint | Description |
| --- | --- | --- |
| `GET` | `/health` | Returns `{"status":"ok"}` |
| `GET` | `/status` | Returns the current progress as a plain integer from 0 to 100 |
| `GET` | `/analysis/status` | Returns the richer structured status payload including progress, phase, and current file |
| `GET` | `/assessment/folders` or `/assessment/namespaces` | Lists namespace folders under the assessment directory |
| `GET` | `/reports` or `/reports/files` | Lists generated report files and timestamps |
| `GET` | `/llm-reports.zip` | Downloads completed LLM reports, appendices, and namespace assets |
| `POST` | `/run` | Analyzes one or more namespaces sequentially |
| `DELETE` | `/reports` | Deletes all entries in the report directory |

Run an analysis by sending either a comma-separated string or a JSON array. The request is rejected when a namespace does not exist or another analysis is already running:

```bash
curl -X POST http://localhost:8000/run \
  -H 'Content-Type: application/json' \
  -d '{"namespaces":["my-namespace","another-namespace"]}'
```

The response contains the selected namespaces, input/output directories, invoked command, exit code, stdout, stderr, and report path for each namespace. A successful run returns HTTP 200; a run with one or more namespace failures returns HTTP 500. Poll `/status` for the legacy integer while `/analysis/status` exposes the richer phase and current file details; use `/reports` to discover generated files.

For each validated namespace, completed reports use `llm-<namespace>.md`,
`llm-<namespace>_appendix.md`, and `llm-<namespace>_assets/`. The namespace
name is preserved; for example, `prod` and `llm-prod` remain distinct.
Namespace names must be DNS-label-safe lowercase names. Legacy `<namespace>.md`
files remain readable and are not renamed or overwritten.

Every completed bundle also contains `llm-<namespace>.manifest.json`. The
manifest lists each report, appendix, and asset with its logical path, ordinal,
MIME type, byte size, and SHA-256 checksum. Its component checksum is
deterministic and is verified before a local bundle is published or added to the
ZIP. Files created or modified after a manifest is written are not inferred as
members of that version.

Version publication is opt-in and uses the configurations API aggregate
`POST /documents/{documentId}/versions` contract. Configure
`KUBEOPTIX_CONFIGURATIONS_URL` or reuse `SYSTEM_SETTINGS_URL`, then submit one
publication target per selected namespace:

```json
{
  "namespaces": ["my-namespace"],
  "publication": {
    "documentId": "00000000-0000-4000-8000-000000000000",
    "expectedCurrentVersionId": null,
    "description": "KubeOptix assessment publication",
    "metadata": {
      "title": "My namespace assessment",
      "description": "Assessment report",
      "projectManager": "Project manager",
      "customer": {"displayName": "Customer", "referenceIds": []},
      "authors": [
        {
          "name": "KubeOptix Analyzer",
          "position": "Service",
          "email": "analyzer@example.test"
        }
      ],
      "locale": "en-US",
      "status": "published"
    }
  }
}
```

For multiple namespaces, use a `publications` array and set `namespace` in
each entry. Retries reuse the same payload-derived `Idempotency-Key`; conflicts
from the configurations API stop the execution without publishing a partial
local bundle. Historical ZIP/PDF retrieval must use the published `versionId`
through configurations and never resolve components from the Analyzer report
directory.

## Development & Testing

To prepare a development environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Then run the analyzer directly:

```bash
python -m agent --artifacts ./data/assessment
```

Run the available test suite with:

```bash
python -m unittest discover -s tests -p 'test_*.py'
```

The offline integration test mocks the LLM and blocks network connections. Set
`KUBEOPTIX_ISSUE89_ASSESSMENT` to the `applications-lab-2` assessment directory
to run it; otherwise it is skipped when that fixture is unavailable. The
deterministic report engine is vendored from KubeOptix Core AI revision
`3649bad97129915bfaf9f0cb43ac91891478ce0e` under its included Apache license.

### Container

The project contains a `Containerfile` that builds the analyzer runtime image. The runtime is designed to read artifact directories from `/app/data` and writes generated reports to `/app/data/reports`.

Build the image from the repository root:

```bash
podman build -t kubeoptix-analyzer .
```

### Deployment

The application is deployed in OpenShift with the Helm chart under `helm/kubeoptix-analyzer`. The chart creates the runtime workload and service, and it can optionally build the image from source with OpenShift `BuildConfig` and `ImageStream` resources.

The installation flow in `install.sh` performs a two-phase deployment:

1. Deploy build resources and trigger the OpenShift image build.
2. Deploy the runtime workload using the build output with `imagePullPolicy: Always`,
   restart the StatefulSet to pull the newly built image even when its tag is
   unchanged, wait for rollout completion, and verify the service is healthy.

### Troubleshooting
After rollout, the Service `/health` check retries up to 12 times, with a
10-second timeout per request and a 5-second delay between failed attempts.
This allows Service endpoints to become available without treating a transient
proxy failure as an installation failure. If all attempts fail, installation
still exits with an error and does not run post-install cleanup.

- If the artifact directory is missing or malformed, the analyzer exits with a clear path error.
- If `SYSTEM_SETTINGS_URL` is unreachable, returns inactive status, or provides no usable credentials in OpenShift, inspect the configuration service and its `/system-settings` response.
- If no credentials are available, configure the selected provider in System Settings or set its corresponding API key.
- If the API reports that a namespace is missing, inspect `/assessment/folders` and verify that the folder name matches exactly.
- If the Helm installation cannot find the release namespace or BuildConfig, verify the namespace exists, `oc whoami` is authenticated, and the chart was installed with the correct values file.
- If the application fails health checks, inspect the pod logs and the service proxy status in OpenShift.
- If reports disappear after a pod restart, enable chart persistence and mount a PVC at `/app/data`.

## Contributing

Contributions are welcome. Read the repository's [CONTRIBUTING.md](CONTRIBUTING.md) before submitting a pull request.

## Security

Do not commit LLM credentials or assessment data. Collected manifests and logs may contain sensitive infrastructure information; handle them according to your organization's data policies. Do not report vulnerabilities through public issues; contact project maintainers through a private channel.

## License

This project is licensed under the [Apache License 2.0](LICENSE).
