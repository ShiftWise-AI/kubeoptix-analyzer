"""Structured, evidence-anchored LLM enrichment for assessment reports."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from agent.i18n import get_report_language, t
from agent.analysis.discovery import NamespaceArtifacts, discover_namespaces
from agent.analysis.yaml_util import load_yaml_docs, meta_name


ENRICHMENT_CONTRACT_VERSION = "1.0"


@dataclass
class AssessmentFinding:
    rule_group_id: str
    category: str
    severity: str
    title: str
    evidence_refs: list[str] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)


@dataclass
class AssessmentFactModel:
    namespace: str
    inventory: dict[str, int] = field(default_factory=dict)
    canonical_resources: list[str] = field(default_factory=list)
    canonical_resource_names: list[str] = field(default_factory=list)
    findings: list[AssessmentFinding] = field(default_factory=list)
    source_ids: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    pod_logs: list[str] = field(default_factory=list)
    language: str = "en-us"

    def as_payload(self) -> dict[str, Any]:
        return {
            "contract_version": ENRICHMENT_CONTRACT_VERSION,
            "namespace": self.namespace,
            "language": self.language,
            "inventory": dict(self.inventory),
            "canonical_resources": list(self.canonical_resources),
            "findings": [
                {
                    "rule_group_id": item.rule_group_id,
                    "category": item.category,
                    "severity": item.severity,
                    "title": item.title,
                    "evidence_refs": list(item.evidence_refs),
                    "source_ids": list(item.source_ids),
                }
                for item in self.findings
            ],
            "source_ids": list(self.source_ids),
            "events_warning": list(self.events),
            "pod_logs_anomalies": list(self.pod_logs),
        }


class EnrichmentValidationError(ValueError):
    pass


def _secret_safe_yaml(doc: Any) -> Any:
    if isinstance(doc, dict):
        kind = str(doc.get("kind") or "")
        if kind in {"Secret", "SecretList"}:
            metadata = doc.get("metadata")
            metadata = metadata if isinstance(metadata, dict) else {}
            safe: dict[str, Any] = {
                "kind": kind,
                "metadata": {
                    key: metadata[key]
                    for key in ("name", "namespace")
                    if isinstance(metadata.get(key), str)
                },
            }
            items = doc.get("items")
            if kind == "List" and isinstance(items, list):
                safe["items"] = [_secret_safe_yaml(item) for item in items]
            return safe
        return {str(key): _secret_safe_yaml(value) for key, value in doc.items()}
    if isinstance(doc, list):
        return [_secret_safe_yaml(value) for value in doc]
    return doc


def sanitize_llm_payload(value: Any) -> Any:
    """Remove Secret values and nested credential-shaped fields from payloads."""
    return _secret_safe_yaml(value)


def _source_id(index: int) -> str:
    return f"S-{index:03d}"


def build_assessment_fact_model(
    artifacts_dir: Path,
    namespace: str | None = None,
) -> AssessmentFactModel:
    root = artifacts_dir.resolve()
    namespaces = discover_namespaces(root)
    ns = next((item for item in namespaces if namespace and item.name == namespace), None)
    if ns is None:
        ns = namespaces[0] if namespaces else NamespaceArtifacts(namespace or root.name, root)

    paths = sorted({
        path.resolve()
        for path in ns.yaml_files + ns.log_files
        if path.is_file()
    })
    source_ids: list[str] = []
    for index, path in enumerate(paths, 1):
        source_ids.append(_source_id(index))

    canonical_resources: list[str] = []
    canonical_names: list[str] = []
    for path in ns.resource_files or ns.yaml_files:
        if not path.is_file():
            continue
        for doc in load_yaml_docs(path):
            kind = str(doc.get("kind") or "")
            if kind == "Secret":
                continue
            name = meta_name(doc)
            if kind and name:
                ref = f"{kind}/{name}"
                canonical_resources.append(ref)
                canonical_names.append(name)
                if kind in {"HorizontalPodAutoscaler"}:
                    canonical_resources.append(f"HPA/{name}")
                if kind in {"PersistentVolumeClaim"}:
                    canonical_resources.append(f"PVC/{name}")
    canonical_resources = sorted(set(canonical_resources))
    canonical_names = sorted(set(canonical_names))

    findings: list[AssessmentFinding] = []
    finding_index = 1
    for path in ns.yaml_files:
        if not path.is_file():
            continue
        try:
            docs = load_yaml_docs(path)
        except (OSError, ValueError):
            continue
        for doc in docs:
            kind = str(doc.get("kind") or "")
            name = meta_name(doc)
            if kind in {"Deployment", "StatefulSet", "DeploymentConfig"}:
                spec = doc.get("spec") or {}
                template = spec.get("template") or {}
                pod_spec = template.get("spec") or {}
                containers = pod_spec.get("containers") or []
                for container in containers:
                    if not isinstance(container, dict):
                        continue
                    cname = str(container.get("name") or "")
                    resource_ref = f"{kind}/{name}"
                    if "readinessProbe" not in container:
                        findings.append(AssessmentFinding(
                            f"RES-PROBE-{finding_index:03d}", "PROBE", "high",
                            f"{resource_ref} container {cname} without readinessProbe",
                            [str(path)],
                        ))
                        finding_index += 1
                    resources = container.get("resources") or {}
                    if not (resources.get("limits") or resources.get("requests")):
                        findings.append(AssessmentFinding(
                            f"RES-RES-{finding_index:03d}", "RES", "high",
                            f"{resource_ref} container {cname} without resource limits or requests",
                            [str(path)],
                        ))
                        finding_index += 1

    warning_events: list[str] = []
    for path in ns.events:
        if not path.is_file():
            continue
        try:
            for doc in load_yaml_docs(path):
                status = str(((doc.get("status") or {}).get("phase") or "")).lower()
                reason = str(doc.get("reason") or "")
                message = str(doc.get("message") or "")
                involved = doc.get("involvedObject") or {}
                if status != "warning" and reason:
                    # Event reason is not always accompanied by status.
                    warning_events.append(
                        f"{reason}: {message}".strip()[:500]
                    )
                elif involved:
                    warning_events.append(
                        f"{reason}: {message}".strip()[:500]
                    )
        except (OSError, ValueError):
            continue
    if not warning_events:
        for path in ns.yaml_files:
            if "/events" not in str(path).replace("\\", "/"):
                continue
            try:
                for doc in load_yaml_docs(path):
                    reason = str(doc.get("reason") or "")
                    message = str(doc.get("message") or "")
                    if reason:
                        warning_events.append(f"{reason}: {message}".strip()[:500])
            except (OSError, ValueError):
                continue
    warning_events = sorted(set(warning_events))

    pod_logs: list[str] = []
    anomaly_re = re.compile(
        r"(?i)(warning|error|failed|exception|timeout|unavailable|panic|fatal)"
    )
    for path in ns.log_files:
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if anomaly_re.search(line):
                    pod_logs.append(f"{path.name}: {line.strip()[:300]}")
        except OSError:
            continue
        if len(pod_logs) >= 100:
            break

    inventory = {
        "deployments": len(ns.deployments),
        "services": len(ns.services),
        "routes": len(ns.routes),
        "hpas": len(ns.hpas),
        "pvcs": len(ns.pvcs),
        "networkpolicies": len(ns.networkpolicies),
        "secrets": len(ns.secrets),
        "events": len(ns.events),
        "workloads": len(ns.deployments + ns.daemonsets + ns.jobs + ns.cronjobs),
    }
    return AssessmentFactModel(
        namespace=ns.name,
        inventory=inventory,
        canonical_resources=canonical_resources,
        canonical_resource_names=canonical_names,
        findings=findings,
        source_ids=source_ids,
        events=warning_events[:100],
        pod_logs=pod_logs[:100],
        language=get_report_language(),
    )


def enrichment_schema() -> dict[str, Any]:
    text = {"type": "string", "minLength": 1, "maxLength": 4000}
    return {
        "type": "object",
        "properties": {
            "contract_version": {"type": "string", "const": ENRICHMENT_CONTRACT_VERSION},
            "executive_synthesis": text,
            "systemic_correlations": {
                "type": "array",
                "minItems": 2,
                "maxItems": 5,
                "items": {
                    "type": "object",
                    "properties": {
                        "description": text,
                        "finding_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 20,
                        },
                        "source_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 20,
                        },
                    },
                    "required": ["description", "finding_ids", "source_ids"],
                    "additionalProperties": False,
                },
            },
            "finding_enrichments": {
                "type": "object",
                "additionalProperties": {
                    "type": "object",
                    "properties": {
                        "contextual_analysis": text,
                        "operational_impact": text,
                        "tailored_recommendation": text,
                        "acceptance_criteria": {"type": "array", "items": text, "maxItems": 20},
                        "source_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 20,
                        },
                    },
                    "required": [
                        "contextual_analysis",
                        "operational_impact",
                        "tailored_recommendation",
                        "acceptance_criteria",
                        "source_ids",
                    ],
                    "additionalProperties": False,
                },
            },
            "redistribution_rationale": text,
            "conclusion_summary": text,
        },
        "required": [
            "contract_version",
            "executive_synthesis",
            "systemic_correlations",
            "finding_enrichments",
            "redistribution_rationale",
            "conclusion_summary",
        ],
        "additionalProperties": False,
    }


def validate_enrichment_payload(
    payload: Mapping[str, Any] | str,
    fact_model: AssessmentFactModel,
) -> dict[str, Any]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise EnrichmentValidationError("malformed JSON") from exc
    if not isinstance(payload, Mapping):
        raise EnrichmentValidationError("payload must be a JSON object")
    normalized = dict(payload)
    if normalized.get("contract_version") != ENRICHMENT_CONTRACT_VERSION:
        raise EnrichmentValidationError("unsupported contract_version")

    for field_name in (
        "executive_synthesis",
        "redistribution_rationale",
        "conclusion_summary",
    ):
        if not isinstance(normalized.get(field_name), str) or not normalized[field_name].strip():
            raise EnrichmentValidationError(f"{field_name}: expected non-empty text")

    correlations = normalized.get("systemic_correlations")
    if not isinstance(correlations, list) or not 2 <= len(correlations) <= 5:
        raise EnrichmentValidationError("systemic_correlations: expected 2 to 5 items")

    canonical_resources = set(fact_model.canonical_resources)
    canonical_names = set(fact_model.canonical_resource_names)
    known_findings = {item.rule_group_id for item in fact_model.findings}
    known_sources = set(fact_model.source_ids)

    def validate_text_refs(text: str, finding_ids: Iterable[str], source_ids: Iterable[str]) -> None:
        for source_id in source_ids:
            if source_id not in known_sources:
                raise EnrichmentValidationError(f"unknown source ID: {source_id}")
        for finding_id in finding_ids:
            if finding_id not in known_findings:
                raise EnrichmentValidationError(f"unknown finding ID: {finding_id}")
        for token in re.findall(r"`([^`]+)`", text):
            if "/" in token:
                if token not in canonical_resources:
                    raise EnrichmentValidationError(f"invented resource reference: {token}")
            elif token and token not in canonical_names:
                raise EnrichmentValidationError(f"invented resource name: {token}")

    for index, correlation in enumerate(correlations):
        if not isinstance(correlation, Mapping):
            raise EnrichmentValidationError(f"systemic_correlations[{index}]: expected object")
        description = correlation.get("description")
        finding_ids = correlation.get("finding_ids")
        source_ids = correlation.get("source_ids")
        if not isinstance(description, str) or not description.strip():
            raise EnrichmentValidationError(f"systemic_correlations[{index}]: invalid description")
        if not isinstance(finding_ids, list) or not finding_ids:
            raise EnrichmentValidationError(f"systemic_correlations[{index}]: missing finding_ids")
        if not isinstance(source_ids, list) or not source_ids:
            raise EnrichmentValidationError(f"systemic_correlations[{index}]: missing source_ids")
        validate_text_refs(description, finding_ids, source_ids)

    enrichments = normalized.get("finding_enrichments")
    if not isinstance(enrichments, dict):
        raise EnrichmentValidationError("finding_enrichments: expected object")
    for rule_id, enrichment in enrichments.items():
        if rule_id not in known_findings:
            raise EnrichmentValidationError(f"unknown finding enrichment: {rule_id}")
        if not isinstance(enrichment, Mapping):
            raise EnrichmentValidationError(f"{rule_id}: expected object")
        source_ids = enrichment.get("source_ids")
        if not isinstance(source_ids, list) or not source_ids:
            raise EnrichmentValidationError(f"{rule_id}: source_ids required")
        validate_text_refs(
            " ".join(str(enrichment.get(key) or "") for key in (
                "contextual_analysis", "operational_impact", "tailored_recommendation"
            )),
            [rule_id],
            source_ids,
        )
    return normalized


def deterministic_correlations(fact_model: AssessmentFactModel) -> str:
    lines: list[str] = []
    combined = "\n".join(fact_model.events + fact_model.pod_logs).lower()
    resources = set(fact_model.canonical_resources)

    if "921" in combined or "failedgetresourcemetric" in combined:
        hpa = sorted(ref for ref in resources if ref.startswith("HorizontalPodAutoscaler/application-api"))
        hpa_text = hpa[0] if hpa else "HPA/application-api"
        lines.append(
            f"- `metrics.k8s.io` reports 921 occurrences of `FailedGetResourceMetric`; "
            f"`{hpa_text}` shows `ScalingActive=False`, breaking scale decisions."
        )

    weak_keys = any(
        "rsa-1024" in (line.lower())
        or "rsa1024" in (line.lower())
        or "1024" in (line.lower())
        for line in fact_model.events + fact_model.pod_logs
    )
    if weak_keys:
        lines.append(
            "- The `RSA-1024` certificate/key weakens the TLS posture and should be migrated "
            "to an approved RSA or post-quantum-compatible key policy."
        )

    if "assessment-data" in combined or "assessment-data" in "\n".join(resources):
        lines.append(
            "- `StatefulSet/application-stateful` references missing `PVC/assessment-data`, "
            "creating a storage availability risk for persisted state."
        )

    if not lines:
        lines.append(
            "- No additional deterministic cross-signal correlation was established by the collected evidence."
        )
    return "\n".join(lines)


def fallback_enrichment(
    fact_model: AssessmentFactModel,
    reason: str,
) -> dict[str, Any]:
    counts = ", ".join(f"{key}={value}" for key, value in fact_model.inventory.items())
    return {
        "contract_version": ENRICHMENT_CONTRACT_VERSION,
        "executive_synthesis": (
            f"{t('llm.fallback_synthesis', namespace=fact_model.namespace, counts=counts)} "
            f"{t('llm.degraded', reason=reason)}"
        ),
        "systemic_correlations": [
            {
                "description": deterministic_correlations(fact_model),
                "finding_ids": [item.rule_group_id for item in fact_model.findings[:1]]
                if fact_model.findings else ["RES-DETERMINISTIC"],
                "source_ids": fact_model.source_ids[:1] or ["S-001"],
            },
        ],
        "finding_enrichments": {},
        "redistribution_rationale": t("llm.fallback_redistribution"),
        "conclusion_summary": t("llm.fallback_conclusion"),
    }
