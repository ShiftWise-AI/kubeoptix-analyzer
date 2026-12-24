"""Markdown report assembly and persistence."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from agent.analysis.configmaps_security import analyze_configmaps
from agent.analysis.discovery import NamespaceArtifacts, discover_namespaces, list_apps
from agent.analysis.manifest_inventory import analyze_manifest_inventory, render_manifest_inventory_md
from agent.analysis.observability import analyze_observability
from agent.analysis.resources import analyze_resources
from agent.analysis.topology import analyze_topology
from agent.analysis.worknodes import discover_worknodes
from agent.analysis.yaml_util import format_cpu_m, format_mem_mi
from agent.i18n import t
from agent.report_sections import REQUIRED_SECTION_KEYS, find_report_section
from agent.visualization.markdown import (
    image_search_dirs,
    strip_unresolvable_image_refs,
)
from agent.visualization.pregenerate import (
    NamespaceVisualizations,
    append_visualizations_to_markdown,
    finalize_report_markdown,
)

_DETAIL_KEYS = ("architecture", "inventory", "resources", "configmaps", "observability")
_INVALID_MARKDOWN = re.compile(
    r"<!--|</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s[^<>]*?)?\s*/?>"
    r"|^\s*(?:```+|~~~+)\s*mermaid\b|[┌┐└┘│─]|^\s*\+[-=]{3,}\+",
    re.I | re.M,
)


def _heading(key: str) -> str:
    return f"{REQUIRED_SECTION_KEYS.index(key) + 1}. {t(f'prompt.section.{key}')}"


def _anchor(heading: str) -> str:
    slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
    return quote(slug, safe="-_")


def validate_report_markdown(content: str) -> None:
    if _INVALID_MARKDOWN.search(content):
        raise ValueError(t("report.invalid_markdown"))


def _section_body(body: str, key: str) -> str:
    lines = body.strip().splitlines()
    if lines and re.match(r"^#{1,2}\s+", lines[0]):
        if find_report_section([(lines[0], "")], key) is not None:
            lines.pop(0)
    return "\n".join(lines).strip()


def _domain_paths(ns: NamespaceArtifacts, key: str) -> list[Path]:
    return {
        "architecture": ns.deployments + ns.services + ns.routes + ns.configmaps,
        "inventory": ns.yaml_files + ns.log_files,
        "resources": ns.deployments + ns.hpas,
        "configmaps": ns.configmaps,
        "observability": ns.log_files + ns.service_monitors + ns.pod_monitors + ns.prometheus_rules,
    }[key]


def _technical_details(ns: NamespaceArtifacts, key: str) -> list[str]:
    if key == "inventory":
        return [render_manifest_inventory_md(ns.name, analyze_manifest_inventory(ns)), ""]
    if key == "architecture":
        topology = analyze_topology(ns)
        relations = [(edge.source, edge.target) for edge in topology.edges]
        if relations:
            return [f"**{t('report.detail.relations')}**", ""] + [
                f"- `{source}` → `{target}`" for source, target in relations
            ] + [""]
    if key == "resources":
        items = analyze_resources(ns).items
        if items:
            lines = [
                f"**{t('report.detail.resources')}**", "",
                t("report.detail.resource_table"), "| --- | --- | --- | --- | --- | --- |",
            ]
            for item in items:
                workload = item.workload.replace("|", "\\|")
                container = item.container.replace("|", "\\|")
                lines.append(
                    f"| `{workload}` | `{container}` | {format_cpu_m(item.cpu_req_m)} | "
                    f"{format_cpu_m(item.cpu_lim_m)} | {format_mem_mi(item.mem_req_mi)} | "
                    f"{format_mem_mi(item.mem_lim_mi)} |"
                )
            return lines + [""]
    if key == "configmaps":
        hits = analyze_configmaps(ns).hits
        if hits:
            entries = sorted({(hit.configmap, hit.key, hit.category) for hit in hits})
            return [f"**{t('report.detail.configmaps')}**", ""] + [
                f"- `{name}` / `{key_name}` — {t(f'cm.cat.{category}')}"
                for name, key_name, category in entries
            ] + [""]
    if key == "observability":
        hits = analyze_observability(ns, list_apps(ns)).log_hits
        if hits:
            entries = sorted({(hit.location, hit.category) for hit in hits})
            return [f"**{t('report.detail.locations')}**", ""] + [
                f"- `{location}` — {category}" for location, category in entries
            ] + [""]
    return []


@dataclass
class ReportBuilder:
    artifacts_dir: Path
    sections: list[tuple[str, str]] = field(default_factory=list)

    def add_section(self, title: str, body: str) -> None:
        title, body = title.strip(), body.strip()
        if not title:
            raise ValueError("Section title cannot be empty")
        validate_report_markdown(title)
        validate_report_markdown(body)
        matched = next(
            (key for key in REQUIRED_SECTION_KEYS if find_report_section([(title, "")], key) is not None),
            None,
        )
        if matched:
            for line in body.splitlines():
                if re.match(r"^\s*#{1,2}\s+", line) and any(
                    key != matched and find_report_section([(line, "")], key) is not None
                    for key in REQUIRED_SECTION_KEYS
                ):
                    raise ValueError(t("report.mixed_sections"))
        for idx, (existing_title, _) in enumerate(self.sections):
            if existing_title.lower() == title.lower() or (
                matched and find_report_section([(existing_title, "")], matched) is not None
            ):
                self.sections[idx] = (title, body)
                return
        self.sections.append((title, body))

    def render(self, appendix_filename: str | None = None) -> str:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            t("report.title"), "", t("report.generated", when=now),
            t("report.artifacts", path=self.artifacts_dir), "", t("report.scope"), "",
        ]
        if not self.sections:
            lines.extend([t("report.no_sections"), "", t("report.no_sections_body"), ""])
            return "\n".join(lines)

        namespaces = discover_namespaces(self.artifacts_dir)
        if namespaces:
            names = ", ".join(f"`{ns.name}`" for ns in namespaces)
            lines.extend([t("report.namespaces", names=names), ""])
        remaining = list(self.sections)
        ordered: list[tuple[str, str, str]] = []
        for key in REQUIRED_SECTION_KEYS:
            index = find_report_section(remaining, key)
            if index is not None:
                _, body = remaining.pop(index)
                ordered.append((key, _heading(key), _section_body(body, key)))
        lines.extend([f"### {t('report.navigation')}", ""])
        lines.extend(f"- [{title}](#{_anchor(title)})" for _, title, _ in ordered)
        lines.append("")
        for key, title, body in ordered:
            lines.extend([f"## {title}", "", body, ""])
            if key in _DETAIL_KEYS:
                if key != "inventory":
                    lines.extend([t(f"report.limit.{key}"), ""])
                has_sources = any(_domain_paths(ns, key) for ns in namespaces)
                if key == "resources" and not has_sources:
                    has_sources = discover_worknodes(self.artifacts_dir).source_dir is not None
                if not has_sources:
                    lines.extend([t("report.no_sources"), ""])
                if appendix_filename:
                    link = f"{quote(appendix_filename)}#{_anchor(title)}"
                    lines.extend([t("report.appendix_link", appendix=link), ""])
        for title, body in remaining:
            lines.extend([f"## {title}", "", body, ""])
        return "\n".join(lines)

    def render_appendix(self, report_filename: str) -> str:
        lines = [t("report.appendix_title"), "", t("report.artifacts", path=self.artifacts_dir), ""]
        namespaces = discover_namespaces(self.artifacts_dir)
        for key in _DETAIL_KEYS:
            if find_report_section(self.sections, key) is None:
                continue
            title = _heading(key)
            link = f"{quote(report_filename)}#{_anchor(title)}"
            lines.extend([f"## {title}", "", t("report.appendix_return", report=link), ""])
            found = False
            for ns in namespaces:
                paths = _domain_paths(ns, key)
                if not paths:
                    continue
                found = True
                lines.extend([f"### `{ns.name}`", "", f"**{t('report.source_paths')}**", ""])
                for path in sorted(set(paths)):
                    try:
                        relative = path.relative_to(self.artifacts_dir)
                    except ValueError:
                        relative = path
                    lines.append(f"- `{relative}`")
                lines.append("")
                lines.extend(_technical_details(ns, key))
            if key == "resources":
                worknodes = discover_worknodes(self.artifacts_dir).source_dir
                if worknodes is not None:
                    found = True
                    lines.extend([f"**{t('report.source_paths')} — worknodes**", ""])
                    for path in sorted((*worknodes.glob("*.yaml"), *worknodes.glob("*.yml"))):
                        lines.append(f"- `{path}`")
                    lines.append("")
            if not found:
                lines.extend([t("report.appendix_empty"), ""])
        return "\n".join(lines)

    def write_bundle(
        self,
        out: Path,
        *,
        visualizations: list[NamespaceVisualizations] | None = None,
    ) -> Path:
        appendix = out.with_name(f"{out.stem}_appendix.md")
        appendix_content = self.render_appendix(out.name)
        if out.stem.startswith("llm-"):
            namespace = out.stem[len("llm-"):]
            assets_dir = out.parent / f"llm-{namespace}_assets"
            assets_dir.mkdir(parents=True, exist_ok=True)

            source_assets = self.artifacts_dir / "report_assets"
            if source_assets.is_dir():
                prefix = f"{namespace}_"
                for source in sorted(source_assets.iterdir()):
                    if source.is_file() and not source.is_symlink() and source.suffix.lower() == ".png":
                        if source.name.startswith(prefix) or namespace == self.artifacts_dir.name:
                            (assets_dir / source.name).write_bytes(source.read_bytes())

            content = strip_unresolvable_image_refs(
                self.render(appendix.name),
                search_dirs=image_search_dirs(self.artifacts_dir, out.parent),
            )
            if visualizations:
                content = append_visualizations_to_markdown(content, visualizations)
            content = re.sub(
                r"\(\./report_assets/([^)]+)\)",
                lambda match: f"(./llm-{namespace}_assets/{match.group(1)})",
                content,
            )
        else:
            content = finalize_report_markdown(
                self.render(appendix.name),
                artifacts_dir=self.artifacts_dir,
                report_dir=out.parent,
                visualizations=visualizations,
            )
        validate_report_markdown(content)
        validate_report_markdown(appendix_content)
        out.parent.mkdir(parents=True, exist_ok=True)
        appendix.write_text(appendix_content, encoding="utf-8")
        out.write_text(content, encoding="utf-8")
        return out

    def write(
        self,
        filename: str = "assessment-report.md",
        *,
        visualizations: list[NamespaceVisualizations] | None = None,
    ) -> Path:
        return self.write_bundle(self.artifacts_dir / filename, visualizations=visualizations)
