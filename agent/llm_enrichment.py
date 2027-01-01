"""Evidence-bounded, single-request enrichment of deterministic findings."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import drawsvg
import httpx

from agent.config import Settings
from agent.llm import LLMClient, LLMError
from kubeoptix_core_ai.report.pipeline import AssessmentBundle
from kubeoptix_core_ai.visualization.png._drawsvg import save_drawing, wrap_text_lines

logger = logging.getLogger(__name__)

_TEXT = {"type": "string", "minLength": 1, "maxLength": 2000}
SCHEMA = {
    "type": "object",
    "properties": {
        "executive_overview": _TEXT,
        "risk_correlations": {
            "type": "array",
            "minItems": 3,
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "description": _TEXT,
                    "finding_ids": {
                        "type": "array", "minItems": 2, "maxItems": 5,
                        "items": {"type": "string"},
                    },
                },
                "required": ["description", "finding_ids"],
                "additionalProperties": False,
            },
        },
        "conclusion_text": _TEXT,
    },
    "required": ["executive_overview", "risk_correlations", "conclusion_text"],
    "additionalProperties": False,
}

_LABELS = {
    "pt-BR": ("Correlações de risco", "Relações sugeridas; valide causalidade com evidências atuais.",
              "Achados no mesmo workload; uma relação causal requer validação."),
    "en-US": ("Risk correlations", "Suggested relationships; validate causality against current evidence.",
              "Findings on the same workload; a causal relationship requires validation."),
    "es-ES": ("Correlaciones de riesgo", "Relaciones propuestas; valide la causalidad con evidencia actual.",
              "Hallazgos en la misma carga; una relación causal requiere validación."),
    "it-IT": ("Correlazioni di rischio", "Relazioni suggerite; verificare la causalità con evidenze attuali.",
              "Risultati sullo stesso workload; una relazione causale richiede verifica."),
}

_RESOURCE_TOKEN_RE = re.compile(r"\b(?:W|POD)-\d{3}\b")
_INTERNAL_RULE_RE = re.compile(r"\b[A-Z]{2,}(?:-[A-Z0-9]+){2,}\b")


@dataclass(frozen=True)
class Enrichment:
    executive_overview: str | None
    correlations: tuple[tuple[str, tuple[str, ...]], ...]
    conclusion_text: str | None
    status: str
    aliases: tuple[tuple[str, str], ...] = ()
    rule_labels: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class _ResourceAliases:
    by_resource: dict[str, str]
    by_alias: dict[str, str]
    by_name: dict[str, str]
    pod_by_name: dict[str, str]
    resources: tuple[dict[str, str], ...]
    canonical_count: int
    historical_pod_count: int


def _severity_value(finding: Any) -> str:
    value = getattr(finding, "severity", "")
    resolved = getattr(value, "value", value)
    return str(resolved).lower()


def _resource_aliases(bundle: AssessmentBundle) -> _ResourceAliases:
    by_resource: dict[str, str] = {}
    by_alias: dict[str, str] = {}
    by_name: dict[str, str] = {}
    pod_by_name: dict[str, str] = {}
    resources: list[dict[str, str]] = []
    workloads = tuple(getattr(bundle.context, "workloads", ()) or ())
    canonical = tuple(workloads)

    canonical_pods: dict[str, str] = {}
    for index, workload in enumerate(canonical, 1):
        alias = f"W-{index:03d}"
        kind = str(getattr(workload, "kind", "") or "Workload")
        name = str(getattr(workload, "name", "") or "").strip()
        resource = f"{kind}/{name}"
        by_resource[resource] = alias
        by_alias[alias] = resource
        if name:
            by_name[name] = alias
        resources.append({
            "id": alias,
            "kind": kind,
            "scope": "canonical_workload",
        })
        for placement in getattr(workload, "placements", ()) or ():
            if pod_name := str(getattr(placement, "pod_name", "") or "").strip():
                canonical_pods[pod_name] = alias
                by_resource[f"Pod/{pod_name}"] = alias

    historical_pods: set[str] = set()
    for event in getattr(bundle.context, "events", ()) or ():
        if str(getattr(event, "involved_kind", "") or "") == "Pod":
            name = str(getattr(event, "involved_name", "") or "").strip()
            if name and name not in canonical_pods:
                historical_pods.add(name)
    for log in getattr(bundle.context, "pod_logs", ()) or ():
        name = str(getattr(log, "pod_name", "") or "").strip()
        if name and name not in canonical_pods:
            historical_pods.add(name)

    for index, name in enumerate(sorted(historical_pods), 1):
        alias = f"POD-{index:03d}"
        resource = f"Pod/{name}"
        by_resource[resource] = alias
        by_alias[alias] = resource
        pod_by_name[name] = alias
        resources.append({
            "id": alias,
            "kind": "Pod",
            "scope": "standalone_or_historical_pod",
        })

    return _ResourceAliases(
        by_resource=by_resource,
        by_alias=by_alias,
        by_name=by_name,
        pod_by_name={**canonical_pods, **pod_by_name},
        resources=tuple(resources),
        canonical_count=len(canonical),
        historical_pod_count=len(historical_pods),
    )


def _finding_resource_ids(finding: Any, aliases: _ResourceAliases) -> tuple[str, ...]:
    values = [
        str(getattr(finding, "analysis", "") or ""),
        *(
            str(getattr(item, "value", "") or "")
            for item in getattr(finding, "evidence", ()) or ()
        ),
    ]
    text = " ".join(values)
    result: list[str] = []
    for resource, alias in aliases.by_resource.items():
        if resource in text and alias not in result:
            result.append(alias)
    for pod_name, alias in aliases.pod_by_name.items():
        if (
            re.search(rf"\bpods?={re.escape(pod_name)}(?:,|\b)", text)
            or re.search(rf"\binvolved=Pod/{re.escape(pod_name)}(?:,|\b)", text)
        ) and alias not in result:
            result.append(alias)
    workload = str(getattr(finding, "workload", "") or "").strip()
    workload_alias = aliases.by_name.get(workload)
    if workload_alias and workload_alias not in result:
        result.append(workload_alias)
    return tuple(result)


def _anonymize_finding_text(value: object, aliases: _ResourceAliases) -> str:
    text = str(value or "")
    replacements = {
        resource: alias for resource, alias in aliases.by_resource.items()
    }
    for resource in sorted(aliases.by_resource, key=len, reverse=True):
        name = resource.rsplit("/", 1)[-1]
        replacements[name] = aliases.by_resource[resource]
    for pod_name, alias in aliases.pod_by_name.items():
        replacements.setdefault(pod_name, alias)
    for source in sorted(replacements, key=len, reverse=True):
        text = re.sub(
            rf"(?<![A-Za-z0-9_.-]){re.escape(source)}(?![A-Za-z0-9_.-])",
            replacements[source],
            text,
        )
    return " ".join(text.split()).strip()


def _finding_signal(finding: Any, aliases: _ResourceAliases) -> str:
    evidence = tuple(getattr(finding, "evidence", ()) or ())
    evidence_text = " ".join(
        str(getattr(item, "value", "") or "") for item in evidence
    )
    analysis = str(getattr(finding, "analysis", "") or "")
    category = str(getattr(finding, "category", "") or "finding").upper()
    rule_id = str(getattr(finding, "rule_id", "") or "").upper()
    combined = f"{analysis} {evidence_text}"

    if category == "EVENT":
        reason_match = re.search(r"\breason=([^,\s]+)", evidence_text)
        count_match = re.search(r"\b(?:ocorrências|count)=(\d+)", evidence_text)
        if reason_match:
            count = f" ({count_match.group(1)}x)" if count_match else ""
            return f"Warning event {reason_match.group(1)}{count}"
    if "ScalingActive=False" in combined:
        suffix = " (metrics.k8s.io unavailable)" if "metrics.k8s.io" in combined.lower() else ""
        return f"HPA ScalingActive=False{suffix}"
    if category == "QOS" and "BestEffort" in combined:
        return "BestEffort QoS: no CPU/memory requests or limits"
    if category in {"MEMORY", "RES"}:
        ratio = re.search(r"(?:ratio|razão)[^\d]*(\d+(?:\.\d+)?)", combined, re.IGNORECASE)
        if ratio:
            return f"Memory limit/request ratio {ratio.group(1)}"
    if rule_id == "CERT-QUANTUM-HIGH":
        return "Certificate key vulnerable to quantum computing or weak key size"
    if rule_id == "CERT-QUANTUM-SAFE":
        return "Certificate key classified as quantum-safe"

    for source in (analysis, evidence_text):
        summary = _anonymize_finding_text(source, aliases)
        if summary:
            return summary[:240].rstrip()
    severity = _severity_value(finding).upper() or "detected"
    return f"{category} finding with {severity} severity"


def _severity_counts(findings: tuple[Any, ...]) -> dict[str, int]:
    counts = Counter(_severity_value(finding) for finding in findings)
    critical = counts["critical"]
    high = counts["high"]
    medium = counts["medium"]
    low = counts["low"]
    info = counts["info"]
    return {
        "total": len(findings),
        "critical": critical,
        "high": high,
        "medium": medium,
        "low": low,
        "info": info,
        "low_plus_info": low + info,
    }


def _localized_rule_label(code: str, signal: str, locale: str) -> str:
    quantum_high = {
        "pt-BR": "certificado vulnerável à computação quântica ou com chave de tamanho fraco",
        "en-US": "certificate vulnerable to quantum computing or using a weak key size",
        "es-ES": "certificado vulnerable a la computación cuántica o con una clave de tamaño débil",
        "it-IT": "certificato vulnerabile al calcolo quantistico o con chiave di dimensione debole",
    }
    quantum_safe = {
        "pt-BR": "certificado resistente a ataques quânticos",
        "en-US": "quantum-safe certificate",
        "es-ES": "certificado resistente a ataques cuánticos",
        "it-IT": "certificato resistente agli attacchi quantistici",
    }
    if code == "CERT-QUANTUM-HIGH":
        return quantum_high[locale]
    if code == "CERT-QUANTUM-SAFE":
        return quantum_safe[locale]
    prefixes = {
        "pt-BR": "condição técnica observada",
        "en-US": "observed technical condition",
        "es-ES": "condición técnica observada",
        "it-IT": "condizione tecnica osservata",
    }
    return f"{prefixes[locale]}: {signal}"


def _deanonymize(value: str, aliases: dict[str, str]) -> str:
    if not aliases:
        if _RESOURCE_TOKEN_RE.search(value):
            raise ValueError("unknown anonymous resource reference")
        return value
    ordered = sorted(aliases, key=len, reverse=True)
    pattern = re.compile(
        r"`*\b(" + "|".join(re.escape(alias) for alias in ordered) + r")\b`*"
    )
    resolved = pattern.sub(lambda match: f"`{aliases[match.group(1)]}`", value)
    if _RESOURCE_TOKEN_RE.search(resolved):
        raise ValueError("unknown anonymous resource reference")
    return resolved


def _naturalize_rule_codes(value: str, labels: dict[str, str]) -> str:
    for code in sorted(labels, key=len, reverse=True):
        value = re.sub(rf"`*\b{re.escape(code)}\b`*", labels[code], value)
    if any(
        not match.group(0).startswith("RES-")
        for match in _INTERNAL_RULE_RE.finditer(value)
    ):
        raise ValueError("internal rule code leaked into LLM prose")
    return value


def _postprocess_llm_text(
    value: str,
    aliases: dict[str, str],
    rule_labels: dict[str, str],
) -> str:
    return _naturalize_rule_codes(_deanonymize(value, aliases), rule_labels)


def _fallback(bundle: AssessmentBundle, locale: str, status: str) -> Enrichment:
    by_workload: dict[str, list] = defaultdict(list)
    for finding in bundle.analysis.findings:
        if finding.id.startswith("RES-") and finding.workload:
            by_workload[finding.workload].append(finding)
    pairs: list[tuple[str, tuple[str, ...]]] = []
    seen: set[tuple[str, str]] = set()
    for findings in by_workload.values():
        for first in findings:
            for second in findings:
                ids = tuple(sorted((first.id, second.id)))
                if first.category != second.category and ids not in seen:
                    seen.add(ids)
                    pairs.append((_LABELS[locale][2], ids))
                    if len(pairs) == 5:
                        return Enrichment(None, tuple(pairs), None, status)
    return Enrichment(None, tuple(pairs), None, status)


def _validated(
    payload: object,
    bundle: AssessmentBundle,
    aliases: dict[str, str],
    rule_labels: dict[str, str],
) -> Enrichment:
    if not isinstance(payload, dict) or set(payload) != set(SCHEMA["required"]):
        raise ValueError("invalid enrichment fields")
    known = {finding.id for finding in bundle.analysis.findings if finding.id.startswith("RES-")}

    def text(value: object) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 2000:
            raise ValueError("invalid enrichment text")
        if re.search(r":latest\b", value, re.IGNORECASE):
            raise ValueError("unverified image tag")
        if any(ref not in known for ref in re.findall(r"\bRES-[A-Z0-9-]+", value)):
            raise ValueError("unknown finding reference")
        return _postprocess_llm_text(value.strip(), aliases, rule_labels)

    correlations = payload["risk_correlations"]
    if not isinstance(correlations, list) or not 3 <= len(correlations) <= 5:
        raise ValueError("expected three to five correlations")
    result = []
    for item in correlations:
        if not isinstance(item, dict) or set(item) != {"description", "finding_ids"}:
            raise ValueError("invalid correlation")
        ids = item["finding_ids"]
        if (not isinstance(ids, list) or not 2 <= len(ids) <= 5
                or not all(isinstance(value, str) and value in known for value in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("invalid correlation references")
        result.append((text(item["description"]), tuple(ids)))
    return Enrichment(
        text(payload["executive_overview"]),
        tuple(result),
        text(payload["conclusion_text"]),
        "active",
        tuple(aliases.items()),
        tuple(rule_labels.items()),
    )


def enrich(bundle: AssessmentBundle, settings: Settings, locale: str) -> Enrichment:
    if not settings.llm_consent:
        return _fallback(bundle, locale, "disabled")
    resource_aliases = _resource_aliases(bundle)
    findings = []
    rule_labels: dict[str, str] = {}
    report_findings = tuple(
        finding
        for finding in bundle.analysis.findings
        if finding.id.startswith("RES-")
    )
    for finding in report_findings:
        resource_ids = _finding_resource_ids(finding, resource_aliases)
        kind_by_alias = {
            item["id"]: item["kind"] for item in resource_aliases.resources
        }
        signal = _finding_signal(finding, resource_aliases)
        workload = next(
            (resource_id for resource_id in resource_ids if resource_id.startswith("W-")),
            resource_ids[0] if resource_ids else None,
        )
        findings.append({
            "id": finding.id,
            "category": finding.category,
            "rule": finding.rule_id or signal,
            "severity": _severity_value(finding).upper(),
            "workload": workload,
            "resource_ids": list(resource_ids),
            "kind": (
                kind_by_alias[resource_ids[0]]
                if len(resource_ids) == 1
                else "Mixed"
                if resource_ids
                else "Namespace"
            ),
            "signal": signal,
            "rule_summary": signal,
        })
        if finding.rule_id:
            rule_labels[finding.rule_id] = _localized_rule_label(
                finding.rule_id,
                signal,
                locale,
            )
    facts = {
        "namespace": bundle.analysis.namespace,
        "workloads": bundle.analysis.workloads_analyzed,
        "worker_nodes": bundle.analysis.worknodes_considered,
        "runtime_metrics_available": bundle.context.has_runtime_metrics,
        "lang": locale,
        "canonical_workload_count": resource_aliases.canonical_count,
        "standalone_or_historical_pod_count": resource_aliases.historical_pod_count,
        "resources": list(resource_aliases.resources),
        "severity_counts": _severity_counts(report_findings),
        "findings": findings,
    }
    messages = [
        {"role": "system", "content": (
            f"Respond only in {locale}, as JSON matching the schema. Use only the supplied facts. "
            "W-NNN IDs identify only canonical workloads; POD-NNN IDs identify standalone or "
            "historical Pods and are excluded from the canonical workload count. "
            "Use the explicit kind field; never infer a workload kind. "
            "Use only the precomputed severity_counts values and never recalculate totals manually. "
            "Never write internal UPPER_SNAKE_CASE or hyphenated rule codes in final prose; "
            "describe their technical meaning naturally in the active language. "
            "Correlations are hypotheses, not confirmed causality; reference only supplied finding IDs. "
            "Do not invent configuration, metrics, resources, or image tags. "
            + json.dumps(SCHEMA, ensure_ascii=False)
        )},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
    ]
    try:
        return _validated(
            LLMClient(settings).chat_json(messages, SCHEMA),
            bundle,
            resource_aliases.by_alias,
            rule_labels,
        )
    except (LLMError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Structured LLM enrichment unavailable: %s: %s", type(exc).__name__, exc)
        return _fallback(bundle, locale, "unavailable")


def render_correlations(enrichment: Enrichment, locale: str, assets_dir: Path) -> str:
    title, note, _ = _LABELS[locale]
    lines = [f"### 14.1 {title}", "", note, ""]
    if not enrichment.correlations:
        return "\n".join(lines)
    drawing = drawsvg.Drawing(1400, 100 + 100 * len(enrichment.correlations))
    drawing.append(drawsvg.Rectangle(0, 0, 1400, drawing.height, fill="white"))
    drawing.append(drawsvg.Text(title, 28, 32, 45, fill="#172554", font_family="DejaVu Sans"))
    aliases = dict(enrichment.aliases)
    rule_labels = dict(enrichment.rule_labels)
    for index, (description, ids) in enumerate(enrichment.correlations):
        description = _postprocess_llm_text(description, aliases, rule_labels)
        y = 80 + index * 100
        drawing.append(drawsvg.Rectangle(32, y, 1336, 82, rx=8, fill="#eff6ff", stroke="#93c5fd"))
        drawing.append(drawsvg.Text(" ↔ ".join(ids), 17, 48, y + 24, fill="#1e40af", font_family="DejaVu Sans"))
        drawing.append(drawsvg.Text(wrap_text_lines(description, 115, max_lines=2), 16, 48, y + 49,
                                    fill="#172554", font_family="DejaVu Sans", line_offset=1.2))
        lines.append(f"- {description} ({', '.join(f'`{item}`' for item in ids)})")
    save_drawing(drawing, assets_dir / "llm-risk-correlation.png")
    lines.extend(["", f"![{title}][fig-llm-risk-correlation]", "", f"*{note}*", ""])
    return "\n".join(lines)
