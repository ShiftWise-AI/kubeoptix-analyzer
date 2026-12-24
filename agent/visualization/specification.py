"""Structured LLM visualization specifications and validation."""

from __future__ import annotations

import json
from math import isfinite
from typing import Any, Iterable, Mapping


SPECIFICATION_VERSION = "1.0"

VISUALIZATION_TYPES = (
    "namespace_architecture",
    "proposed_architecture",
    "workloads",
    "external_communication",
    "internal_dependencies",
    "placement",
    "cpu_memory",
    "qos_distribution",
    "observability",
)

ELEMENT_TYPES = (
    "namespace",
    "workload",
    "pod",
    "service",
    "route",
    "external",
    "config",
    "node",
    "hpa",
    "other",
)

RELATIONSHIP_TYPES = (
    "routes",
    "targets",
    "ingress",
    "calls",
    "uses",
    "hosts",
    "depends_on",
)

UNITS = (
    "none",
    "count",
    "percent",
    "cores",
    "m",
    "Mi",
    "Gi",
    "bytes",
    "seconds",
    "milliseconds",
)

SECTIONS = (
    "architecture",
    "inventory",
    "resources",
    "observability",
)

MAX_PAYLOAD_CHARS = 200_000
MAX_VISUALIZATIONS = 32
MAX_ELEMENTS = 200
MAX_RELATIONSHIPS = 500
MAX_VALUES = 500
MAX_LABEL_CHARS = 200
MAX_REFERENCE_CHARS = 500


class VisualizationSpecError(ValueError):
    pass


def visualization_spec_schema() -> dict[str, Any]:
    evidence = {
        "type": "array",
        "items": {"type": "string", "minLength": 1, "maxLength": MAX_REFERENCE_CHARS},
        "minItems": 1,
        "maxItems": 64,
    }
    return {
        "type": "object",
        "properties": {
            "contract_version": {"type": "string", "const": SPECIFICATION_VERSION},
            "visualizations": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_VISUALIZATIONS,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "minLength": 1, "maxLength": 128},
                        "type": {"type": "string", "enum": list(VISUALIZATION_TYPES)},
                        "title": {"type": "string", "minLength": 1, "maxLength": MAX_LABEL_CHARS},
                        "section": {"type": "string", "enum": list(SECTIONS)},
                        "status": {"type": "string", "enum": ["observed", "proposed", "unavailable"]},
                        "evidence_refs": evidence,
                        "elements": {
                            "type": "array",
                            "maxItems": MAX_ELEMENTS,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "id": {"type": "string", "minLength": 1, "maxLength": 128},
                                    "type": {"type": "string", "enum": list(ELEMENT_TYPES)},
                                    "label": {"type": "string", "minLength": 1, "maxLength": MAX_LABEL_CHARS},
                                    "evidence_refs": evidence,
                                },
                                "required": ["id", "type", "label", "evidence_refs"],
                                "additionalProperties": False,
                            },
                        },
                        "relationships": {
                            "type": "array",
                            "maxItems": MAX_RELATIONSHIPS,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "source": {"type": "string", "minLength": 1, "maxLength": 128},
                                    "target": {"type": "string", "minLength": 1, "maxLength": 128},
                                    "type": {"type": "string", "enum": list(RELATIONSHIP_TYPES)},
                                    "label": {"type": "string", "maxLength": MAX_LABEL_CHARS},
                                    "evidence_refs": evidence,
                                },
                                "required": ["source", "target", "type", "evidence_refs"],
                                "additionalProperties": False,
                            },
                        },
                        "values": {
                            "type": "array",
                            "maxItems": MAX_VALUES,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "label": {"type": "string", "minLength": 1, "maxLength": MAX_LABEL_CHARS},
                                    "value": {"type": "number"},
                                    "unit": {"type": "string", "enum": list(UNITS)},
                                    "evidence_refs": evidence,
                                },
                                "required": ["label", "value", "unit", "evidence_refs"],
                                "additionalProperties": False,
                            },
                        },
                        "layout": {
                            "type": "object",
                            "properties": {
                                "direction": {"type": "string", "enum": ["LR", "TB"]},
                                "arrangement": {"type": "string", "enum": ["flowchart", "composition"]},
                            },
                            "required": ["direction", "arrangement"],
                            "additionalProperties": False,
                        },
                    },
                    "required": [
                        "id", "type", "title", "section", "status",
                        "evidence_refs", "elements", "relationships", "values", "layout",
                    ],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["contract_version", "visualizations"],
        "additionalProperties": False,
    }


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise VisualizationSpecError(f"{path}: expected an object")
    return value


def _require_list(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise VisualizationSpecError(f"{path}: expected an array")
    return value


def _require_string(value: Any, path: str, max_chars: int = MAX_LABEL_CHARS) -> str:
    if not isinstance(value, str) or not value.strip():
        raise VisualizationSpecError(f"{path}: expected a non-empty string")
    if len(value) > max_chars:
        raise VisualizationSpecError(f"{path}: string exceeds {max_chars} characters")
    return value


def _validate_evidence_refs(
    value: Any,
    path: str,
    known_refs: frozenset[str] | None,
) -> list[str]:
    refs = _require_list(value, path)
    if not refs:
        raise VisualizationSpecError(f"{path}: at least one evidence reference is required")
    if len(refs) > 64:
        raise VisualizationSpecError(f"{path}: exceeds 64 evidence references")
    result: list[str] = []
    for index, ref in enumerate(refs):
        text = _require_string(ref, f"{path}[{index}]", MAX_REFERENCE_CHARS)
        if known_refs is not None and text not in known_refs:
            raise VisualizationSpecError(f"{path}[{index}]: unknown evidence reference")
        if text not in result:
            result.append(text)
    return result


def validate_visualization_spec(
    payload: Mapping[str, Any] | str,
    *,
    known_evidence_refs: Iterable[str] | None = None,
    max_payload_chars: int = MAX_PAYLOAD_CHARS,
) -> dict[str, Any]:
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise VisualizationSpecError("payload: malformed JSON") from exc
        if len(payload) > max_payload_chars:
            raise VisualizationSpecError(
                f"payload: exceeds {max_payload_chars} characters"
            )
        payload = parsed

    spec = _require_mapping(payload, "payload")
    try:
        payload_chars = len(json.dumps(spec, ensure_ascii=False))
    except (TypeError, ValueError) as exc:
        raise VisualizationSpecError("payload: not JSON-serializable") from exc
    if payload_chars > max_payload_chars:
        raise VisualizationSpecError(
            f"payload: exceeds {max_payload_chars} characters"
        )
    if spec.get("contract_version") != SPECIFICATION_VERSION:
        raise VisualizationSpecError(
            f"contract_version: expected {SPECIFICATION_VERSION}"
        )

    visualizations = _require_list(spec.get("visualizations"), "visualizations")
    if not visualizations:
        raise VisualizationSpecError("visualizations: at least one item is required")
    if len(visualizations) > MAX_VISUALIZATIONS:
        raise VisualizationSpecError(
            f"visualizations: exceeds {MAX_VISUALIZATIONS} items"
        )

    known_refs = (
        frozenset(known_evidence_refs)
        if known_evidence_refs is not None
        else None
    )
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for index, raw_visualization in enumerate(visualizations):
        path = f"visualizations[{index}]"
        viz = _require_mapping(raw_visualization, path)
        if set(viz) - set(visualization_spec_schema()["properties"]["visualizations"]["items"]["properties"]):
            raise VisualizationSpecError(f"{path}: unsupported field")

        viz_id = _require_string(viz.get("id"), f"{path}.id", 128)
        if viz_id in seen_ids:
            raise VisualizationSpecError(f"{path}.id: duplicate visualization id")
        seen_ids.add(viz_id)
        viz_type = viz.get("type")
        if viz_type not in VISUALIZATION_TYPES:
            raise VisualizationSpecError(f"{path}.type: unsupported visualization type")
        title = _require_string(viz.get("title"), f"{path}.title")
        section = viz.get("section")
        if section not in SECTIONS:
            raise VisualizationSpecError(f"{path}.section: unsupported report section")
        status = viz.get("status")
        if status not in ("observed", "proposed", "unavailable"):
            raise VisualizationSpecError(f"{path}.status: unsupported status")
        evidence_refs = _validate_evidence_refs(
            viz.get("evidence_refs"), f"{path}.evidence_refs", known_refs
        )

        elements = _require_list(viz.get("elements"), f"{path}.elements")
        if len(elements) > MAX_ELEMENTS:
            raise VisualizationSpecError(f"{path}.elements: exceeds {MAX_ELEMENTS} items")
        element_ids: set[str] = set()
        normalized_elements: list[dict[str, Any]] = []
        for element_index, raw_element in enumerate(elements):
            element_path = f"{path}.elements[{element_index}]"
            element = _require_mapping(raw_element, element_path)
            if set(element) - {"id", "type", "label", "evidence_refs"}:
                raise VisualizationSpecError(f"{element_path}: unsupported field")
            element_id = _require_string(element.get("id"), f"{element_path}.id", 128)
            if element_id in element_ids:
                raise VisualizationSpecError(f"{element_path}.id: duplicate element id")
            element_ids.add(element_id)
            element_type = element.get("type")
            if element_type not in ELEMENT_TYPES:
                raise VisualizationSpecError(f"{element_path}.type: unsupported element type")
            normalized_elements.append({
                "id": element_id,
                "type": element_type,
                "label": _require_string(
                    element.get("label"), f"{element_path}.label"
                ),
                "evidence_refs": _validate_evidence_refs(
                    element.get("evidence_refs"),
                    f"{element_path}.evidence_refs",
                    known_refs,
                ),
            })

        relationships = _require_list(
            viz.get("relationships"), f"{path}.relationships"
        )
        if len(relationships) > MAX_RELATIONSHIPS:
            raise VisualizationSpecError(
                f"{path}.relationships: exceeds {MAX_RELATIONSHIPS} items"
            )
        normalized_relationships: list[dict[str, Any]] = []
        for relationship_index, raw_relationship in enumerate(relationships):
            relationship_path = f"{path}.relationships[{relationship_index}]"
            relationship = _require_mapping(raw_relationship, relationship_path)
            if set(relationship) - {
                "source", "target", "type", "label", "evidence_refs"
            }:
                raise VisualizationSpecError(f"{relationship_path}: unsupported field")
            source = _require_string(
                relationship.get("source"), f"{relationship_path}.source", 128
            )
            target = _require_string(
                relationship.get("target"), f"{relationship_path}.target", 128
            )
            if source not in element_ids or target not in element_ids:
                raise VisualizationSpecError(
                    f"{relationship_path}: source and target must reference element ids"
                )
            relationship_type = relationship.get("type")
            if relationship_type not in RELATIONSHIP_TYPES:
                raise VisualizationSpecError(
                    f"{relationship_path}.type: unsupported relationship type"
                )
            label = relationship.get("label")
            if label is not None:
                label = _require_string(label, f"{relationship_path}.label")
            normalized_relationships.append({
                "source": source,
                "target": target,
                "type": relationship_type,
                "label": label,
                "evidence_refs": _validate_evidence_refs(
                    relationship.get("evidence_refs"),
                    f"{relationship_path}.evidence_refs",
                    known_refs,
                ),
            })

        values = _require_list(viz.get("values"), f"{path}.values")
        if len(values) > MAX_VALUES:
            raise VisualizationSpecError(f"{path}.values: exceeds {MAX_VALUES} items")
        normalized_values: list[dict[str, Any]] = []
        for value_index, raw_value in enumerate(values):
            value_path = f"{path}.values[{value_index}]"
            value_spec = _require_mapping(raw_value, value_path)
            if set(value_spec) - {"label", "value", "unit", "evidence_refs"}:
                raise VisualizationSpecError(f"{value_path}: unsupported field")
            number = value_spec.get("value")
            if (
                isinstance(number, bool)
                or not isinstance(number, (int, float))
                or not isfinite(float(number))
                or float(number) < 0
            ):
                raise VisualizationSpecError(
                    f"{value_path}.value: expected a finite non-negative number"
                )
            unit = value_spec.get("unit")
            if unit not in UNITS:
                raise VisualizationSpecError(f"{value_path}.unit: unsupported unit")
            normalized_values.append({
                "label": _require_string(
                    value_spec.get("label"), f"{value_path}.label"
                ),
                "value": float(number),
                "unit": unit,
                "evidence_refs": _validate_evidence_refs(
                    value_spec.get("evidence_refs"),
                    f"{value_path}.evidence_refs",
                    known_refs,
                ),
            })

        layout = _require_mapping(viz.get("layout"), f"{path}.layout")
        if set(layout) - {"direction", "arrangement"}:
            raise VisualizationSpecError(f"{path}.layout: unsupported field")
        if layout.get("direction") not in ("LR", "TB"):
            raise VisualizationSpecError(f"{path}.layout.direction: expected LR or TB")
        if layout.get("arrangement") not in ("flowchart", "composition"):
            raise VisualizationSpecError(
                f"{path}.layout.arrangement: expected flowchart or composition"
            )

        if status == "proposed" and viz_type != "proposed_architecture":
            raise VisualizationSpecError(
                f"{path}: proposed status requires proposed_architecture"
            )
        if status == "observed" and viz_type == "proposed_architecture":
            raise VisualizationSpecError(
                f"{path}: proposed_architecture requires proposed status"
            )

        normalized.append({
            "id": viz_id,
            "type": viz_type,
            "title": title,
            "section": section,
            "status": status,
            "evidence_refs": evidence_refs,
            "elements": normalized_elements,
            "relationships": normalized_relationships,
            "values": normalized_values,
            "layout": dict(layout),
        })

    return {"contract_version": SPECIFICATION_VERSION, "visualizations": normalized}
