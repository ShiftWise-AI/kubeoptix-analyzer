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
from agent.visualization.models import CompositionDataset, PieSlice
from agent.visualization.png.assets import safe_asset_filename
from agent.visualization.png.composition import render_composition_png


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

        self._last_diagram_engine = None
        return t("diagram.unavailable"), None
