"""Geração de PNGs e referências Markdown para o relatório."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import t
from agent.visualization.kubediagrams import is_kubediagrams_available, render_manifests
from agent.visualization.markdown import embedded_markdown_image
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


def collect_topology_manifests(ns: NamespaceArtifacts) -> tuple[Path, ...]:
    paths: list[Path] = []
    paths.extend(ns.deployments)
    paths.extend(ns.pods)
    paths.extend(ns.services)
    paths.extend(ns.routes)
    paths.extend(ns.hpas)
    paths.extend(ns.configmaps)
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in paths:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            unique.append(path)
    return tuple(unique)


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
    _last_diagram_engine: str | None = field(default=None, init=False, repr=False)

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
        """Retorna bloco Markdown da imagem e engine usado (kubediagrams|matplotlib)."""
        output = self.output_path(viz_id)
        manifests = collect_topology_manifests(ns)

        if manifests and is_kubediagrams_available() and render_manifests(manifests, output):
            self._last_diagram_engine = "kubediagrams"
            lines = [
                t("diagram.kube"),
                "",
                embedded_markdown_image(title, output),
            ]
            return "\n".join(lines), "kubediagrams"

        render_flowchart_png(_topology_flowchart(ns, topo, title), output)
        self._last_diagram_engine = "matplotlib"
        lines = [
            t("diagram.fallback"),
            "",
            embedded_markdown_image(title, output),
        ]
        return "\n".join(lines), "matplotlib"
