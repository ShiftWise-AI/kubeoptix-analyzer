"""Pré-geração de gráficos e diagramas para relatórios com LLM."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import time
from pathlib import Path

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


def _report_has_embedded_images(content: str) -> bool:
    return "data:image/png;base64," in content


def embedded_image_count(content: str) -> int:
    return content.count("data:image/png;base64,")


def append_visualizations_to_markdown(
    content: str,
    visualizations: list[NamespaceVisualizations],
) -> str:
    """Anexa visualizações pré-geradas quando o relatório ainda não tem PNGs embutidos."""
    if not visualizations or _report_has_embedded_images(content):
        return content
    catalog = format_visualization_catalog(visualizations)
    return f"{content.rstrip()}\n\n## {t('viz.heading')}\n\n{catalog}\n"


def append_missing_visualizations(
    sections: list[tuple[str, str]],
    visualizations: list[NamespaceVisualizations],
) -> list[tuple[str, str]]:
    """Garante que o relatório referencia PNGs quando o LLM não os incluiu."""
    body = "\n".join(text for _, text in sections)
    if not visualizations or _report_has_embedded_images(body):
        return sections

    catalog = format_visualization_catalog(visualizations)
    updated = list(sections)
    updated.append((t("viz.heading"), catalog))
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
    if visualizations and embedded_image_count(content) == 0:
        catalog = format_visualization_catalog(visualizations)
        content = f"{content.rstrip()}\n\n## {t('viz.heading')}\n\n{catalog}\n"
    return strip_local_image_refs(content)
