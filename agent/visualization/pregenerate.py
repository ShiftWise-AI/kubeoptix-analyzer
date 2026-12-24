"""Pré-geração de gráficos e diagramas para relatórios com LLM."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import re
import time
from pathlib import Path

from PIL import Image

from agent.analysis.discovery import NamespaceArtifacts, discover_namespaces, list_apps
from agent.analysis.observability import analyze_observability
from agent.analysis.resources import analyze_resources
from agent.analysis.topology import analyze_topology
from agent.analysis.worknodes import discover_worknodes
from agent.i18n import t
from agent.visualization.markdown import (
    embed_markdown_images,
    image_search_dirs,
    strip_local_image_refs,
    strip_unresolvable_image_refs,
)
from agent.report_sections import (
    append_to_markdown_report_section,
    find_report_section,
    markdown_report_section_body,
)
from agent.visualization.report_assets import ReportAssets

logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class NamespaceVisualizations:
    namespace: str
    topology_md: str
    memory_chart_md: str
    cpu_chart_md: str
    errors_by_app_md: str
    errors_by_category_md: str
    llm_sections: dict[str, list[str]] | None = None


def visualization_source_inventory(
    visualizations: list[NamespaceVisualizations],
) -> list[dict[str, object]]:
    inventory: list[dict[str, object]] = []
    for viz in visualizations:
        inventory.extend([
            {
                "id": f"{viz.namespace}_topology",
                "type": "namespace_architecture",
                "section": "architecture",
                "source": ["deployments", "pods", "services", "routes", "hpas", "configmaps"],
                "conditional": False,
            },
            {
                "id": f"{viz.namespace}_mem_limits_by_app",
                "type": "cpu_memory",
                "section": "resources",
                "source": ["resources"],
                "conditional": "No memory limits means no data.",
            },
            {
                "id": f"{viz.namespace}_cpu_limits_by_app",
                "type": "cpu_memory",
                "section": "resources",
                "source": ["resources"],
                "conditional": "No CPU limits means no data.",
            },
            {
                "id": f"{viz.namespace}_errors_by_app",
                "type": "observability",
                "section": "observability",
                "source": ["logs"],
                "conditional": "Only available log patterns are shown.",
            },
            {
                "id": f"{viz.namespace}_errors_by_category",
                "type": "observability",
                "section": "observability",
                "source": ["logs"],
                "conditional": "Only available log patterns are shown.",
            },
        ])
    return inventory


def _render_namespace_visualizations(
    ns: NamespaceArtifacts,
    assets: ReportAssets,
    worknodes,
) -> NamespaceVisualizations:
    started_at = time.monotonic()
    logger.debug("Analyzing visualization inputs namespace=%s", ns.name)
    apps = list_apps(ns)
    topo = analyze_topology(ns)
    resources = analyze_resources(ns, worknodes=worknodes)
    obs = analyze_observability(ns, apps)

    logger.debug("Rendering topology namespace=%s", ns.name)
    topology_md, _ = assets.render_topology(
        f"{ns.name}_topology",
        t("viz.title_architecture", namespace=ns.name),
        ns,
        topo,
    )

    mem_counter = {
        app: int(round(summary.mem_lim_mi))
        for app, summary in resources.by_app.items()
        if summary.mem_lim_mi > 0
    }
    cpu_counter = {
        app: int(round(summary.cpu_lim_m))
        for app, summary in resources.by_app.items()
        if summary.cpu_lim_m > 0
    }

    logger.debug("Rendering resource and error charts namespace=%s", ns.name)
    memory_chart_md = assets.render_composition(
        f"{ns.name}_mem_limits_by_app",
        t("viz.title_memory"),
        mem_counter,
    )
    cpu_chart_md = assets.render_composition(
        f"{ns.name}_cpu_limits_by_app",
        t("viz.title_cpu"),
        cpu_counter,
    )
    errors_by_app_md = assets.render_composition(
        f"{ns.name}_errors_by_app",
        t("viz.title_errors_app"),
        obs.errors_by_app,
        include_other=True,
    )
    errors_by_category_md = assets.render_composition(
        f"{ns.name}_errors_by_category",
        t("viz.title_errors_cat"),
        obs.errors_by_category,
        include_other=True,
    )

    logger.debug("Visualizations complete namespace=%s elapsed_s=%.1f", ns.name, time.monotonic() - started_at)
    return NamespaceVisualizations(
        namespace=ns.name,
        topology_md=topology_md,
        memory_chart_md=memory_chart_md,
        cpu_chart_md=cpu_chart_md,
        errors_by_app_md=errors_by_app_md,
        errors_by_category_md=errors_by_category_md,
    )


def generate_all_visualizations(
    artifacts_dir: Path,
) -> tuple[ReportAssets, list[NamespaceVisualizations]]:
    assets = ReportAssets(assets_dir=artifacts_dir / "report_assets")
    logger.debug("Discovering worknodes and namespaces artifacts=%s", artifacts_dir)
    worknodes = discover_worknodes(artifacts_dir)
    namespaces = discover_namespaces(artifacts_dir)
    logger.debug("Discovered namespaces=%s assets_dir=%s", len(namespaces), assets.assets_dir)
    results = [
        _render_namespace_visualizations(ns, assets, worknodes) for ns in namespaces
    ]
    return assets, results


def format_visualization_catalog(
    visualizations: list[NamespaceVisualizations],
) -> str:
    if not visualizations:
        return t("viz.none")

    lines = [
        t("viz.intro"),
        "",
    ]
    for viz in visualizations:
        lines.extend(
            [
                t("viz.ns_architecture", namespace=viz.namespace),
                "",
                viz.topology_md,
                "",
                t("viz.ns_memory", namespace=viz.namespace),
                "",
                viz.memory_chart_md,
                "",
                t("viz.ns_cpu", namespace=viz.namespace),
                "",
                viz.cpu_chart_md,
                "",
                t("viz.ns_errors_app", namespace=viz.namespace),
                "",
                viz.errors_by_app_md,
                "",
                t("viz.ns_errors_cat", namespace=viz.namespace),
                "",
                viz.errors_by_category_md,
                "",
                "---",
                "",
            ]
        )
    return "\n".join(lines).rstrip()


def format_visualization_metadata(
    visualizations: list[NamespaceVisualizations],
    assets: ReportAssets,
) -> str:
    figures = []
    for viz in visualizations:
        if viz.llm_sections:
            for blocks in viz.llm_sections.values():
                for block in blocks:
                    match = re.search(r"\((?:\./)?report_assets/([^)]+\.png)\)", block)
                    if match is None:
                        continue
                    filename = match.group(1)
                    viz_id = Path(filename).stem
                    path = assets.output_path(viz_id)
                    exists = path.is_file()
                    width = height = None
                    if exists:
                        with Image.open(path) as image:
                            width, height = image.size
                    figures.append({
                        "namespace": "",
                        "id": viz_id,
                        "filename": filename,
                        "path": assets.image_relpath(viz_id),
                        "size_bytes": path.stat().st_size if exists else None,
                        "width": width,
                        "height": height,
                        "status": "ready" if exists else "missing",
                    })
            continue
        for suffix in (
            "topology",
            "mem_limits_by_app",
            "cpu_limits_by_app",
            "errors_by_app",
            "errors_by_category",
        ):
            viz_id = f"{viz.namespace}_{suffix}"
            path = assets.output_path(viz_id)
            exists = path.is_file()
            width = height = None
            if exists:
                with Image.open(path) as image:
                    width, height = image.size
            figures.append({
                "namespace": viz.namespace,
                "id": viz_id,
                "filename": path.name,
                "path": assets.image_relpath(viz_id),
                "size_bytes": path.stat().st_size if exists else None,
                "width": width,
                "height": height,
                "status": "ready" if exists else "missing",
            })
    return json.dumps({"figures": figures}, ensure_ascii=False)


def embedded_image_count(content: str) -> int:
    return content.count("data:image/png;base64,")


def append_visualizations_to_markdown(
    content: str,
    visualizations: list[NamespaceVisualizations],
) -> str:
    """Place every generated visualization in its matching numbered section."""
    if not visualizations:
        return content

    llm_sections = {
        section_key
        for viz in visualizations
        for section_key in (viz.llm_sections or {})
    }
    image_uri = re.compile(r"!\[[^\]]*\]\((data:image/png;base64,[^)]+)\)")
    specs = (
        ("architecture", "viz.ns_architecture", "topology_md"),
        ("resources", "viz.ns_memory", "memory_chart_md"),
        ("resources", "viz.ns_cpu", "cpu_chart_md"),
        ("observability", "viz.ns_errors_app", "errors_by_app_md"),
        ("observability", "viz.ns_errors_cat", "errors_by_category_md"),
    )
    pending: list[str] = []

    for viz in visualizations:
        for section_key, heading_key, attr_name in specs:
            if section_key in llm_sections:
                continue
            markdown = getattr(viz, attr_name)
            match = image_uri.search(markdown)
            if match is None and section_key != "architecture":
                continue

            body = markdown_report_section_body(content, section_key)
            if body is None:
                pending.extend(
                    [t(heading_key, namespace=viz.namespace), markdown.strip()]
                )
                continue
            if match is not None and match.group(1) in body:
                continue
            if match is None and markdown.strip() in body:
                continue

            block = (
                f"{t(heading_key, namespace=viz.namespace)}\n\n"
                f"{markdown.strip()}"
            )
            content = append_to_markdown_report_section(content, section_key, block)

        for section_key, blocks in (viz.llm_sections or {}).items():
            body = markdown_report_section_body(content, section_key)
            if body is None:
                pending.extend(blocks)
                continue
            for block in blocks:
                if block in body:
                    continue
                content = append_to_markdown_report_section(
                    content,
                    section_key,
                    block,
                )

    if pending:
        pending_markdown = "\n\n".join(pending)
        content = (
            f"{content.rstrip()}\n\n## {t('viz.heading')}\n\n"
            f"{pending_markdown}\n"
        )
    return content


def append_missing_visualizations(
    sections: list[tuple[str, str]],
    visualizations: list[NamespaceVisualizations],
) -> list[tuple[str, str]]:
    """Place every generated visualization in its corresponding report section."""
    if not visualizations:
        return sections

    llm_sections = {
        section_key
        for viz in visualizations
        for section_key in (viz.llm_sections or {})
    }
    updated = list(sections)
    pending: list[str] = []
    image_uri = re.compile(r"!\[[^\]]*\]\((data:image/png;base64,[^)]+)\)")

    section_visualizations = (
        ("architecture", "viz.ns_architecture", ("topology_md",)),
        (
            "resources",
            "viz.ns_memory",
            ("memory_chart_md",),
        ),
        (
            "resources",
            "viz.ns_cpu",
            ("cpu_chart_md",),
        ),
        (
            "observability",
            "viz.ns_errors_app",
            ("errors_by_app_md",),
        ),
        (
            "observability",
            "viz.ns_errors_cat",
            ("errors_by_category_md",),
        ),
    )

    for viz in visualizations:
        for section_key, heading_key, attr_names in section_visualizations:
            if section_key in llm_sections:
                continue
            markdown = getattr(viz, attr_names[0])
            match = image_uri.search(markdown)
            if match is None and section_key != "architecture":
                continue

            index = find_report_section(updated, section_key)
            heading = t(heading_key, namespace=viz.namespace)
            if index is None:
                pending.extend((heading, markdown))
                continue

            title, body = updated[index]
            if match is not None and match.group(1) in body:
                continue
            if match is None and markdown.strip() in body:
                continue
            block = f"{heading}\n\n{markdown.strip()}"
            updated[index] = (title, f"{body.rstrip()}\n\n{block}".strip())

        for section_key, blocks in (viz.llm_sections or {}).items():
            index = find_report_section(updated, section_key)
            if index is None:
                pending.extend(blocks)
                continue
            title, body = updated[index]
            for block in blocks:
                if block in body:
                    continue
                body = f"{body.rstrip()}\n\n{block}".strip()
            updated[index] = (title, body)

    if pending:
        updated.append((t("viz.heading"), "\n\n".join(pending)))
    return updated


def sanitize_section_markdown(
    body: str,
    *,
    artifacts_dir: Path,
    report_dir: Path | None = None,
) -> str:
    """Converte PNGs locais em base64 e remove paths relativos inventados pelo LLM."""
    search_dirs = image_search_dirs(artifacts_dir, report_dir)
    body = strip_unresolvable_image_refs(body, search_dirs=search_dirs)
    body = embed_markdown_images(body, search_dirs=search_dirs)
    return strip_local_image_refs(body)


def finalize_report_markdown(
    content: str,
    *,
    artifacts_dir: Path,
    report_dir: Path | None = None,
    visualizations: list[NamespaceVisualizations] | None = None,
) -> str:
    """Garante PNGs como stream base64 no corpo do Markdown (compatível com PDF)."""
    content = sanitize_section_markdown(
        content,
        artifacts_dir=artifacts_dir,
        report_dir=report_dir,
    )
    if visualizations:
        content = append_visualizations_to_markdown(content, visualizations)
    return strip_local_image_refs(content)
