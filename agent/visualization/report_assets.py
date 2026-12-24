"""Geração de PNGs e referências Markdown para o relatório."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import re

import drawsvg
from PIL import Image
from resvg_py import svg_to_bytes

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import t
from agent.visualization.markdown import embedded_markdown_image
from agent.visualization.spec_renderer import VisualizationRenderError
from agent.visualization.models import (
    CompositionDataset,
    DiagramEdge,
    DiagramNode,
    FlowchartDataset,
    PieSlice,
)
from agent.visualization.png.assets import safe_asset_filename
from agent.visualization.png.composition import render_composition_png
from agent.visualization.png.flowchart import render_flowchart_png
from agent.visualization.markdown import markdown_image
from agent.visualization.spec_renderer import (
    VisualizationRenderError,
    render_specification_png,
)


def _topology_flowchart(ns: NamespaceArtifacts, topo: TopologyResult, title: str) -> FlowchartDataset:
    nodes: dict[str, DiagramNode] = {}
    edges: list[DiagramEdge] = []

    def add_node(node_id: str, node_type: str, label: str) -> str:
        nodes.setdefault(node_id, DiagramNode(node_id, node_type, label))
        return node_id

    apps = set(topo.apps)
    services: dict[str, str] = {}
    for service in topo.services:
        name = service.get("name", "")
        if not name:
            continue
        service_id = add_node(f"service:{name}", "service", f"Service\n{name}")
        target = service.get("target") or service.get("app") or name
        app_id = add_node(f"app:{target}", "workload", target)
        services[name] = service_id
        apps.add(target)
        edges.append(DiagramEdge(service_id, app_id, "routes"))

    if topo.routes:
        external_id = add_node("external:user", "external", t("diagram.external_user"))
        for route in topo.routes:
            name = route.get("name") or route.get("host") or ns.name
            route_id = add_node(
                f"route:{name}",
                "route",
                f"Route\n{route.get('host') or name}",
            )
            edges.append(DiagramEdge(external_id, route_id, "ingress"))
            service_name = route.get("service", "")
            target_id = services.get(service_name)
            if target_id is None:
                target_app = route.get("app") or name
                target_id = add_node(f"app:{target_app}", "workload", target_app)
                apps.add(target_app)
            edges.append(DiagramEdge(route_id, target_id, "targets"))

    for app in sorted(apps):
        add_node(f"app:{app}", "workload", app)

    for source, target in topo.http_deps:
        source_id = add_node(f"app:{source}", "workload", source)
        target_id = add_node(f"app:{target}", "workload", target)
        edges.append(DiagramEdge(source_id, target_id, "calls"))

    for app, reference in topo.config_refs:
        app_id = add_node(f"app:{app}", "workload", app)
        ref_id = add_node(f"config:{reference}", "configuration", reference)
        edges.append(DiagramEdge(app_id, ref_id, "uses"))

    if not nodes:
        add_node(
            f"namespace:{ns.name}",
            "external",
            f"{t('diagram.namespace_node', namespace=ns.name)}\n"
            f"{t('diagram.namespace_empty')}",
        )

    return FlowchartDataset(
        title=title,
        direction="LR",
        nodes=tuple(nodes.values()),
        edges=tuple(edges),
    )


@dataclass
class ReportAssets:
    """Pasta de imagens PNG referenciadas pelo relatório Markdown."""

    assets_dir: Path
    prefix: str = "report_assets"

    def __post_init__(self) -> None:
        self.assets_dir.mkdir(parents=True, exist_ok=True)

    def output_path(self, viz_id: str) -> Path:
        return self.assets_dir / safe_asset_filename(viz_id)

    def image_relpath(self, viz_id: str) -> str:
        return f"{self.prefix}/{safe_asset_filename(viz_id)}"

    def render_visualization_spec(
        self,
        visualization: Mapping[str, object],
    ) -> tuple[str, str]:
        viz_id = str(visualization["id"])
        title = str(visualization["title"])
        status = str(visualization["status"])
        if status == "unavailable":
            return "", t("viz.source_unavailable")
        output = self.output_path(viz_id)
        output.unlink(missing_ok=True)
        try:
            render_specification_png(visualization, output)
        except VisualizationRenderError as exc:
            raise VisualizationRenderError(f"{viz_id}: {exc}") from exc
        return self.image_relpath(viz_id), markdown_image(
            title,
            self.image_relpath(viz_id),
        )

    def render_composition(
        self,
        viz_id: str,
        title: str,
        data: Mapping[str, int] | Counter,
        *,
        limit: int = 12,
        include_other: bool = False,
    ) -> str:
        items = sorted(data.items(), key=lambda item: -item[1])[:limit]
        if include_other and isinstance(data, Counter):
            shown = sum(value for _, value in items)
            total = sum(data.values())
            if total > shown:
                items.append((t("chart.other"), total - shown))
        if not items:
            return t("viz.no_data")

        dataset = CompositionDataset(
            title=title,
            slices=tuple(PieSlice(label=str(label), value=float(value)) for label, value in items),
        )
        output = self.output_path(viz_id)
        render_composition_png(dataset, output)
        return embedded_markdown_image(title, output)

    def render_topology(
        self,
        viz_id: str,
        title: str,
        ns: NamespaceArtifacts,
        topo: TopologyResult,
    ) -> tuple[str, str | None]:
        output = self.output_path(viz_id)
        render_flowchart_png(_topology_flowchart(ns, topo, title), output)
        lines = [
            t("diagram.fallback"),
            "",
            embedded_markdown_image(title, output),
        ]
        return "\n".join(lines), "drawsvg"

    def render_catalog_figure(
        self,
        viz_id: str,
        title: str,
        *,
        rows: Mapping[str, object] | None = None,
        wide: bool = False,
        question: str | None = None,
        legend: str | None = None,
        synthesis: str | None = None,
    ) -> str:
        width = 1800 if wide else 1400
        row_items = list((rows or {}).items())
        height = max(360, 120 + len(row_items) * 72)
        drawing = drawsvg.Drawing(width, height, origin=(0, 0))
        drawing.append(drawsvg.Rectangle(0, 0, width, height, fill="#FFFFFF"))
        drawing.append(drawsvg.Text(
            str(title)[:110], 18, 32, 44,
            font_family="DejaVu Sans", font_weight="bold", fill="#0F172A",
        ))

        if not row_items:
            drawing.append(drawsvg.Text(
                t("chart.empty"), 14, width / 2, height / 2,
                font_family="DejaVu Sans", text_anchor="middle", fill="#64748B",
            ))
        else:
            for index, (label, value) in enumerate(row_items):
                y = 82 + index * 72
                text = str(label).strip()
                if len(text) > 46:
                    text = text[:45].rstrip() + "..."
                drawing.append(drawsvg.Text(
                    text, 12, 32, y + 18,
                    font_family="DejaVu Sans", fill="#334155",
                ))
                bar_x = 500 if wide else 420
                bar_width = width - bar_x - 180
                drawing.append(drawsvg.Rectangle(
                    bar_x, y, bar_width, 32, rx=6, ry=6,
                    fill="#F1F5F9", stroke="#CBD5E1", stroke_width=1,
                ))
                try:
                    pct = max(0.0, min(100.0, float(value)))
                except (TypeError, ValueError):
                    pct = 0.0
                if pct:
                    drawing.append(drawsvg.Rectangle(
                        bar_x, y, bar_width * pct / 100.0, 32, rx=6, ry=6,
                        fill="#2563EB",
                    ))
                drawing.append(drawsvg.Text(
                    f"{pct:.1f}%", 12, width - 150, y + 21,
                    font_family="DejaVu Sans Mono", fill="#0F172A",
                ))

        svg = drawing.as_svg()
        png = svg_to_bytes(
            svg_string=svg,
            background="#FFFFFF",
            width=width,
            height=height,
        )
        output = self.output_path(viz_id)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(png)
        with Image.open(output) as image:
            image.load()
            if image.convert("RGB").getpixel((0, 0)) != (255, 255, 255):
                raise VisualizationRenderError("layout: PNG background is not white")

        guide = question or t("viz.figure_question")
        legend_text = legend or t("viz.figure_legend")
        synthesis_text = synthesis or t("viz.figure_synthesis")
        alt = str(title).replace("[", "").replace("]", "").replace('"', "")
        catalog_suffixes = {
            "workload_scorecard": "workload-scorecard",
            "capacity": "capacity",
            "qos": "qos",
            "workload_sizing": "workload-sizing",
            "quota_saturation": "quota-saturation",
            "network_exposure": "network-exposure",
            "certificate_dashboard": "certificate-dashboard",
            "event_chain": "event-chain",
            "llm_risk_correlation": "llm-risk-correlation",
        }
        slug = next(
            (catalog_id for suffix, catalog_id in catalog_suffixes.items() if viz_id.endswith(f"_{suffix}")),
            "".join(ch.lower() if ch.isalnum() else "-" for ch in viz_id).strip("-"),
        )
        if viz_id == "proposed_ns_no_app":
            slug = "proposed-ns-no-app"
        return (
            f"*{guide}*\n\n"
            f"![{alt}][fig-{slug}]\n\n"
            f"_*Legenda:* {legend_text}_\n\n"
            f"*{synthesis_text}*"
        )
