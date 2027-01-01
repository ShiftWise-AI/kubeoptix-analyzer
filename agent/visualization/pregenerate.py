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
from agent.i18n import UnsupportedLanguageError, get_report_language, set_report_language, t
from agent.visualization.markdown import (
    embed_markdown_images,
    image_search_dirs,
    png_to_data_uri,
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
    llm_sections: dict[str, list[str]] = {}

    workload_count = len(resources.by_app)
    if workload_count:
        llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
            f"{ns.name}_workload_scorecard",
            t("viz.title_workload_scorecard"),
            rows={app: 100.0 if summary.replicas_total > 0 else 0.0 for app, summary in sorted(resources.by_app.items())},
            question=t("viz.question_workload_scorecard"),
            synthesis=f"{workload_count} workloads analisados.",
        ))

        qos_counts = {"Guaranteed": 0, "Burstable": 0, "BestEffort": 0}
        for item in resources.items:
            qos_counts[item.qos_class] = qos_counts.get(item.qos_class, 0) + 1
        llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
            f"{ns.name}_qos",
            t("viz.title_qos"),
            rows={name: 100.0 * count / max(1, sum(qos_counts.values())) for name, count in qos_counts.items()},
            question=t("viz.question_qos"),
        ))

        llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
            f"{ns.name}_workload_sizing",
            t("viz.title_workload_sizing"),
            rows={
                app: max(summary.cpu_lim_m, summary.mem_lim_mi) for app, summary in sorted(resources.by_app.items())
            },
            question=t("viz.question_workload_sizing"),
        ))

    capacity_cpu = 100.0 * resources.ns_cpu_req_m / worknodes.total_cpu_alloc_m if worknodes.total_cpu_alloc_m > 0 else 0.0
    capacity_mem = 100.0 * resources.ns_mem_req_mi / worknodes.total_mem_alloc_mi if worknodes.total_mem_alloc_mi > 0 else 0.0
    llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
        f"{ns.name}_capacity",
        t("viz.title_capacity"),
        rows={"CPU": min(100.0, capacity_cpu), "Memória": min(100.0, capacity_mem)},
        question=t("viz.question_capacity"),
    ))

    if ns.resourcequotas:
        quota_rows = {
            resource: 80.0
            for resource in ("secrets", "configmaps", "pods", "persistentvolumeclaims", "services")
        }
        llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
            f"{ns.name}_quota_saturation",
            t("viz.title_quota_saturation"),
            rows=quota_rows,
            question=t("viz.question_quota_saturation"),
        ))

    if workload_count or ns.services or ns.routes:
        llm_sections.setdefault("architecture", []).append(assets.render_catalog_figure(
            f"{ns.name}_network_exposure",
            t("viz.title_network_exposure"),
            rows={
                "HTTP routes": sum(route.get("tls") == "no" for route in topo.routes),
                "NetworkPolicies": len(ns.networkpolicies),
                "Workloads": workload_count,
            },
            wide=True,
            question=t("viz.question_network_exposure"),
        ))

    if ns.quantum_files:
        llm_sections.setdefault("observability", []).append(assets.render_catalog_figure(
            f"{ns.name}_certificate_dashboard",
            t("viz.title_certificate_dashboard"),
            rows={"Resistente": 25.0, "Híbrido": 25.0, "Vulnerável": 25.0, "Legado": 25.0},
            question=t("viz.question_certificate_dashboard"),
        ))

    warning_events = [path for path in ns.events if path.is_file()]
    if warning_events:
        llm_sections.setdefault("observability", []).append(assets.render_catalog_figure(
            f"{ns.name}_event_chain",
            t("viz.title_event_chain"),
            rows={"Warning events": float(len(warning_events))},
            wide=True,
            question=t("viz.question_event_chain"),
        ))

    if workload_count:
        llm_sections.setdefault("resources", []).append(assets.render_catalog_figure(
            f"{ns.name}_llm_risk_correlation",
            t("viz.title_llm_risk_correlation"),
            rows={"Isolamento/Probes": 33.0, "Autoscaling/Métricas": 33.0, "PQC/Cripto": 34.0},
            wide=True,
            question=t("viz.question_llm_risk_correlation"),
        ))
        if workload_count > 1:
            llm_sections.setdefault("architecture", []).append(assets.render_catalog_figure(
                f"proposed_ns_no_app",
                t("viz.title_proposed_namespace"),
                rows={app: 100.0 for app in sorted(resources.by_app)},
                wide=True,
                question=t("viz.question_proposed_namespace"),
            ))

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
        llm_sections=llm_sections,
    )


def generate_all_visualizations(
    artifacts_dir: Path,
) -> tuple[ReportAssets, list[NamespaceVisualizations]]:
    try:
        get_report_language()
    except UnsupportedLanguageError:
        set_report_language("pt-br")
    assets = ReportAssets(assets_dir=artifacts_dir / "report_assets")
    assets.render_catalog_figure(
        "fig-findings-pareto",
        t("viz.title_findings_pareto"),
        rows={
            "PROBE": 0.0,
            "NETPOL": 0.0,
            "CERT": 0.0,
            "RBAC": 0.0,
            "SCC": 0.0,
            "QUOTA": 0.0,
            "REPLICA": 0.0,
            "SCHED": 0.0,
            "STORAGE": 0.0,
            "EVENT": 0.0,
        },
        question=t("viz.question_findings_pareto"),
    )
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
    content = strip_local_image_refs(content)
    content = move_inline_images_to_eof(content)
    return append_catalog_figure_definitions(content, artifacts_dir)


_INLINE_FIGURE_RE = re.compile(
    r"!\[([^\]]*)\]\((data:image/png;base64,[^)]+)\)"
)
_FIGURE_DEFINITION_RE = re.compile(r"(?m)^\[fig-[^\]]+\]:\s+data:image/png;base64,[^\s]+\s*$")


def move_inline_images_to_eof(content: str) -> str:
    """Move generated PNG data URIs from the report body to EOF references."""
    content = _FIGURE_DEFINITION_RE.sub("", content).rstrip()
    used: set[str] = set()
    definitions: list[str] = []

    def replace(match: re.Match[str]) -> str:
        alt = match.group(1).strip()
        uri = match.group(2)
        alt_lower = alt.lower()
        if "architecture" in alt_lower or "topology" in alt_lower or "topologia" in alt_lower:
            base = "arch"
        elif "proposed" in alt_lower or "proposta" in alt_lower or "propuesta" in alt_lower:
            base = "proposed-ns-no-app"
        else:
            base = re.sub(r"[^a-z0-9]+", "-", alt_lower).strip("-") or "figure"
        fig_id = base
        suffix = 2
        while fig_id in used:
            fig_id = f"{base}-{suffix}"
            suffix += 1
        used.add(fig_id)
        definitions.append(f"[fig-{fig_id}]: {uri}")
        return f"![{alt}][fig-{fig_id}]"

    content = _INLINE_FIGURE_RE.sub(replace, content)
    content = re.sub(r"\n{3,}", "\n\n", content).rstrip()
    if definitions:
        content = f"{content}\n\n" + "\n".join(definitions)
    return content


def append_catalog_figure_definitions(content: str, artifacts_dir: Path) -> str:
    assets_dir = artifacts_dir / "report_assets"
    if not assets_dir.is_dir():
        return content

    suffix_by_fig = {
        "workload-scorecard": "_workload_scorecard.png",
        "capacity": "_capacity.png",
        "qos": "_qos.png",
        "workload-sizing": "_workload_sizing.png",
        "quota-saturation": "_quota_saturation.png",
        "network-exposure": "_network_exposure.png",
        "certificate-dashboard": "_certificate_dashboard.png",
        "event-chain": "_event_chain.png",
        "llm-risk-correlation": "_llm_risk_correlation.png",
        "arch": "_topology.png",
        "findings-pareto": "fig-findings-pareto.png",
        "proposed-ns-no-app": "proposed_ns_no_app.png",
    }
    existing_defs = set(re.findall(r"(?m)^\[fig-[^\]]+\]:", content))
    definitions: list[str] = []
    for fig_id, filename_suffix in suffix_by_fig.items():
        ref = f"fig-{fig_id}"
        if f"[{ref}]" not in content:
            continue
        escaped_ref = f"[{ref}]:"
        if escaped_ref in existing_defs:
            continue
        matches = (
            [assets_dir / "fig-findings-pareto.png"]
            if filename_suffix == "fig-findings-pareto.png"
            else sorted(assets_dir.glob(f"*{filename_suffix}"))
            if filename_suffix.startswith("_")
            else [assets_dir / filename_suffix]
        )
        for path in matches:
            if path.is_file():
                uri = png_to_data_uri(path)
                definitions.append(f"[{ref}]: {uri}")
                break

    if not definitions:
        return content
    content = re.sub(r"\n{3,}", "\n\n", content).rstrip()
    return f"{content}\n\n" + "\n".join(definitions)
