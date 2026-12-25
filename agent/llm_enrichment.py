"""Evidence-bounded, single-request enrichment of deterministic findings."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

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


@dataclass(frozen=True)
class Enrichment:
    executive_overview: str | None
    correlations: tuple[tuple[str, tuple[str, ...]], ...]
    conclusion_text: str | None
    status: str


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


def _validated(payload: object, bundle: AssessmentBundle) -> Enrichment:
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
        return value.strip()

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
    return Enrichment(text(payload["executive_overview"]), tuple(result),
                      text(payload["conclusion_text"]), "active")


def enrich(bundle: AssessmentBundle, settings: Settings, locale: str) -> Enrichment:
    if not settings.llm_consent:
        return _fallback(bundle, locale, "disabled")
    workload_ids: dict[str, str] = {}
    findings = []
    for finding in bundle.analysis.findings:
        if not finding.id.startswith("RES-"):
            continue
        workload = None
        if finding.workload:
            workload = workload_ids.setdefault(finding.workload, f"W-{len(workload_ids) + 1:03d}")
        findings.append({
            "id": finding.id,
            "category": finding.category,
            "rule": finding.rule_id,
            "severity": finding.severity.value,
            "workload": workload,
        })
    facts = {
        "namespace": bundle.analysis.namespace,
        "workloads": bundle.analysis.workloads_analyzed,
        "worker_nodes": bundle.analysis.worknodes_considered,
        "runtime_metrics_available": bundle.context.has_runtime_metrics,
        "findings": findings,
    }
    messages = [
        {"role": "system", "content": (
            f"Respond only in {locale}, as JSON matching the schema. Use only the supplied facts. "
            "Workload IDs are anonymous; identical IDs refer to the same workload. "
            "Correlations are hypotheses, not confirmed causality; reference only supplied finding IDs. "
            "Do not invent configuration, metrics, resources, or image tags. "
            + json.dumps(SCHEMA, ensure_ascii=False)
        )},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
    ]
    try:
        return _validated(LLMClient(settings).chat_json(messages, SCHEMA), bundle)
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
    for index, (description, ids) in enumerate(enrichment.correlations):
        y = 80 + index * 100
        drawing.append(drawsvg.Rectangle(32, y, 1336, 82, rx=8, fill="#eff6ff", stroke="#93c5fd"))
        drawing.append(drawsvg.Text(" ↔ ".join(ids), 17, 48, y + 24, fill="#1e40af", font_family="DejaVu Sans"))
        drawing.append(drawsvg.Text(wrap_text_lines(description, 115, max_lines=2), 16, 48, y + 49,
                                    fill="#172554", font_family="DejaVu Sans", line_offset=1.2))
        lines.append(f"- {description} ({', '.join(f'`{item}`' for item in ids)})")
    save_drawing(drawing, assets_dir / "llm-risk-correlation.png")
    lines.extend(["", f"![{title}][fig-llm-risk-correlation]", "", f"*{note}*", ""])
    return "\n".join(lines)
