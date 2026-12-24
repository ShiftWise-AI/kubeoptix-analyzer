"""Recursive inventory of YAML manifests without exposing manifest values."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import yaml

from agent.analysis.discovery import NamespaceArtifacts
from agent.i18n import t


@dataclass
class ManifestInventory:
    files: int = 0
    documents: int = 0
    parse_errors: int = 0
    kinds: Counter[str] = field(default_factory=Counter)


def analyze_manifest_inventory(ns: NamespaceArtifacts) -> ManifestInventory:
    inventory = ManifestInventory(files=len(ns.yaml_files))
    for path in ns.yaml_files:
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                docs = list(yaml.safe_load_all(stream))
                for doc in docs:
                    if not isinstance(doc, dict):
                        continue
                    inventory.documents += 1
                    kind = str(doc.get("kind") or t("manifest.unknown_kind"))
                    inventory.kinds[kind] += 1
        except (OSError, yaml.YAMLError):
            inventory.parse_errors += 1
    return inventory


def render_manifest_inventory_md(
    namespace: str,
    inventory: ManifestInventory,
) -> str:
    lines = [
        t("manifest.inventory_heading", namespace=namespace),
        "",
        t(
            "manifest.inventory_summary",
            files=inventory.files,
            documents=inventory.documents,
            errors=inventory.parse_errors,
        ),
        "",
        f"| {t('manifest.kind_header')} | {t('manifest.count_header')} |",
        "| --- | ---: |",
    ]
    lines.extend(
        f"| `{kind}` | {count} |"
        for kind, count in sorted(inventory.kinds.items(), key=lambda item: item[0].lower())
    )
    if not inventory.kinds:
        lines.append("| — | 0 |")
    return "\n".join(lines)
