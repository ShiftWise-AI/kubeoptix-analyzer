"""Ferramentas de geração de gráficos e diagramas para o agente LLM."""

from __future__ import annotations

import re
import json
from pathlib import Path

from agent.analysis.discovery import NamespaceArtifacts, discover_namespaces, list_apps
from agent.analysis.topology import analyze_topology, topology_for_applications
from agent.i18n import t
from agent.tools.base import FunctionTool, object_schema
from agent.visualization.pregenerate import (
    NamespaceVisualizations,
    format_visualization_metadata,
    generate_all_visualizations,
)
from agent.visualization.report_assets import ReportAssets
from agent.visualization.specification import (
    VisualizationSpecError,
    validate_visualization_spec,
    visualization_spec_schema,
)
from agent.visualization.spec_renderer import VisualizationRenderError


def build_visualization_tools(
    artifacts_dir: Path,
    assets: ReportAssets,
    catalog: list[NamespaceVisualizations],
) -> list[FunctionTool]:
    def list_visualizations() -> str:
        return format_visualization_metadata(catalog, assets)

    def render_composition_chart(
        viz_id: str,
        title: str,
        data: dict[str, int | float],
    ) -> str:
        if not data:
            return t("tool.no_data")
        normalized = {str(key): float(value) for key, value in data.items()}
        return assets.render_composition(viz_id, title, normalized)

    def render_topology_diagram(namespace: str) -> str:
        namespaces = {ns.name: ns for ns in discover_namespaces(artifacts_dir)}
        ns = namespaces.get(namespace)
        if ns is None:
            available = ", ".join(sorted(namespaces)) or t("tool.none")
            return t("tool.ns_missing", namespace=namespace, available=available)
        topo = analyze_topology(ns)
        markdown, engine = assets.render_topology(
            f"{namespace}_topology",
            t("viz.title_architecture", namespace=namespace),
            ns,
            topo,
        )
        return f"Engine: {engine}\n\n{markdown}"

    def render_proposed_topology_diagram(
        source_namespace: str,
        proposed_namespace: str,
        applications: list[str],
    ) -> str:
        if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", proposed_namespace):
            return t("tool.split_invalid_namespace", namespace=proposed_namespace)

        namespaces = {ns.name: ns for ns in discover_namespaces(artifacts_dir)}
        source = namespaces.get(source_namespace)
        if source is None:
            available = ", ".join(sorted(namespaces)) or t("tool.none")
            return t("tool.ns_missing", namespace=source_namespace, available=available)
        if proposed_namespace in namespaces:
            return t("tool.split_namespace_exists", namespace=proposed_namespace)

        selected = set(applications)
        if not selected:
            return t("tool.split_no_apps")
        available_apps = set(list_apps(source))
        unknown_apps = sorted(selected - available_apps)
        if unknown_apps:
            return t(
                "tool.split_apps_missing",
                applications=", ".join(unknown_apps),
                available=", ".join(sorted(available_apps)) or t("tool.none"),
            )

        topology, external_dependencies = topology_for_applications(
            analyze_topology(source),
            selected,
        )
        proposed = NamespaceArtifacts(name=proposed_namespace, root=source.root)
        markdown, engine = assets.render_topology(
            f"proposed_{source_namespace}_{proposed_namespace}_topology",
            t("viz.title_proposed_architecture", namespace=proposed_namespace),
            proposed,
            topology,
        )
        result = f"Engine: {engine}\n\n{markdown}"
        if external_dependencies:
            dependencies = ", ".join(
                f"{source_app} → {target_app}"
                for source_app, target_app in external_dependencies
            )
            result += f"\n\n{t('tool.split_external_dependencies', dependencies=dependencies)}"
        return result

    def regenerate_visualizations() -> str:
        nonlocal assets, catalog
        assets, catalog = generate_all_visualizations(artifacts_dir)
        return (
            f"{t('tool.regenerated', count=len(catalog))}\n\n"
            + format_visualization_metadata(catalog, assets)
        )

    def submit_visualization_spec(
        spec: dict | None = None,
        **kwargs,
    ) -> str:
        payload = spec if isinstance(spec, dict) else kwargs
        try:
            normalized = validate_visualization_spec(payload)
        except VisualizationSpecError as exc:
            return t("tool.visualization_spec_invalid", error=str(exc))
        llm_sections: dict[str, list[str]] = {}
        rendered_ids: list[str] = []
        try:
            for visualization in normalized["visualizations"]:
                relpath, markdown = assets.render_visualization_spec(visualization)
                section = str(visualization["section"])
                title = str(visualization["title"])
                if relpath:
                    llm_sections.setdefault(section, []).append(
                        f"### {title}\n\n{markdown}"
                    )
                    rendered_ids.append(str(visualization["id"]))
                else:
                    llm_sections.setdefault(section, []).append(
                        f"### {title}\n\n{markdown}"
                    )
        except VisualizationRenderError as exc:
            return t("tool.visualization_spec_invalid", error=str(exc))
        if llm_sections:
            catalog.append(NamespaceVisualizations(
                namespace="llm",
                topology_md="",
                memory_chart_md="",
                cpu_chart_md="",
                errors_by_app_md="",
                errors_by_category_md="",
                llm_sections=llm_sections,
            ))
        return (
            t("tool.visualization_spec_accepted")
            + "\n"
            + json.dumps({
                "contract_version": normalized["contract_version"],
                "rendered_ids": rendered_ids,
                "visualizations": normalized["visualizations"],
            }, ensure_ascii=False)
        )

    return [
        FunctionTool(
            name="list_visualizations",
            description=(
                "Lista apenas metadados das figuras: ID, arquivo, tamanho, dimensões, "
                "status e caminho relativo. As imagens são inseridas ao finalizar o relatório."
            ),
            parameters=object_schema({}),
            handler=list_visualizations,
        ),
        FunctionTool(
            name="render_composition_chart",
            description=(
                "Gera um gráfico de composição (donut) em PNG e retorna o Markdown "
                "da imagem para incluir no relatório."
            ),
            parameters=object_schema(
                {
                    "viz_id": {
                        "type": "string",
                        "description": "Identificador único do arquivo (ex.: ns_cpu_limits)",
                    },
                    "title": {
                        "type": "string",
                        "description": "Título exibido no gráfico",
                    },
                    "data": {
                        "type": "object",
                        "description": "Mapa label -> valor numérico",
                        "additionalProperties": {"type": "number"},
                    },
                },
                required=["viz_id", "title", "data"],
            ),
            handler=render_composition_chart,
        ),
        FunctionTool(
            name="render_topology_diagram",
            description=(
                "Gera diagrama de arquitetura PNG (KubeDiagrams ou matplotlib) "
                "para um namespace e retorna o Markdown da imagem."
            ),
            parameters=object_schema(
                {
                    "namespace": {
                        "type": "string",
                        "description": "Nome do namespace OpenShift",
                    }
                },
                required=["namespace"],
            ),
            handler=render_topology_diagram,
        ),
        FunctionTool(
            name="render_proposed_topology_diagram",
            description=(
                "Gera PNG de uma divisão proposta, filtrada pelos nomes das aplicações "
                "do namespace de origem. Use apenas grupos sustentados pelos manifests."
            ),
            parameters=object_schema(
                {
                    "source_namespace": {
                        "type": "string",
                        "description": "Namespace existente nos artefatos",
                    },
                    "proposed_namespace": {
                        "type": "string",
                        "description": "Nome DNS válido do namespace proposto",
                    },
                    "applications": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Aplicações existentes que compõem a proposta",
                    },
                },
                required=["source_namespace", "proposed_namespace", "applications"],
            ),
            handler=render_proposed_topology_diagram,
        ),
        FunctionTool(
            name="submit_visualization_spec",
            description=(
                "Valida uma especificação estruturada de diagramas/gráficos "
                "sem executar código ou renderizar imagens."
            ),
            parameters=visualization_spec_schema(),
            handler=submit_visualization_spec,
        ),
        FunctionTool(
            name="regenerate_visualizations",
            description=(
                "Regenera todos os gráficos e diagramas padrão dos namespaces "
                "e retorna os metadados atualizados, sem conteúdo das imagens."
            ),
            parameters=object_schema({}),
            handler=regenerate_visualizations,
        ),
    ]
