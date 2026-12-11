from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import clear_report_language, set_report_language
from agent.visualization.kubediagrams import _tune_dot_layout, bundled_config_path
from agent.visualization.png.export_config import layout_profile_for_output
from agent.visualization.pregenerate import generate_all_visualizations
from agent.visualization.report_assets import (
    ReportAssets,
    _topology_flowchart,
    collect_topology_manifests,
)

_SAMPLE_DOT = """digraph G {
\tgraph [rankdir=LR]
\tsubgraph cluster_Workloads {
\t\tgraph [rank=min]
\t\t11111111111111111111111111111111 [label=Deployment]
\t\t22222222222222222222222222222222 [label=StatefulSet]
\t\tsubgraph cluster_Pods {
\t\t\t33333333333333333333333333333333 [label=Pod]
\t\t}
\t}
\tsubgraph cluster_Configuration {
\t\t44444444444444444444444444444444 [label=ConfigMap]
\t}
\tsubgraph cluster_Networking {
\t\t55555555555555555555555555555555 [label=Service]
\t}
}
"""


class KubeDiagramsLayoutTests(unittest.TestCase):
    def test_core_ai_kubediagrams_config_is_packaged(self) -> None:
        self.assertTrue(bundled_config_path().is_file())

    def test_namespace_topology_uses_architecture_layout(self) -> None:
        self.assertEqual(
            layout_profile_for_output(Path("orders_topology.png")),
            "architecture",
        )

    def test_architecture_dot_uses_core_ai_landscape_layout(self) -> None:
        tuned = _tune_dot_layout(_SAMPLE_DOT, layout_profile="architecture")

        self.assertIn("rankdir=TB", tuned)
        self.assertIn('size="16.0,6.5"', tuned)
        self.assertIn("splines=ortho", tuned)
        self.assertIn("{ rank=same;", tuned)
        self.assertIn("[style=invis weight=200 minlen=1]", tuned)

    def test_topology_diagram_includes_pods_and_autoscalers(self) -> None:
        workloads = Path("deployments/api.yaml")
        pod = Path("pods/api-123.yaml")
        service = Path("services/api.yaml")
        route = Path("routes/api.yaml")
        hpa = Path("hpa/api.yaml")
        configmap = Path("configmaps/api.yaml")
        ns = NamespaceArtifacts(
            name="orders",
            root=Path("orders"),
            deployments=[workloads],
            pods=[pod],
            services=[service],
            routes=[route],
            hpas=[hpa],
            configmaps=[configmap],
        )

        self.assertEqual(
            collect_topology_manifests(ns),
            (workloads, pod, service, route, hpa, configmap),
        )

    def test_missing_kubediagrams_renders_topology_png_fallback(self) -> None:
        with TemporaryDirectory() as tmp:
            ns = NamespaceArtifacts(name="orders", root=Path(tmp))
            assets = ReportAssets(assets_dir=Path(tmp) / "report_assets")
            set_report_language("pt-br")
            self.addCleanup(clear_report_language)

            markdown, engine = assets.render_topology(
                "orders_topology",
                "Architecture — orders",
                ns,
                TopologyResult(apps=["api"]),
            )

            self.assertEqual(engine, "matplotlib")
            self.assertIn("data:image/png;base64,", markdown)
            self.assertTrue(assets.output_path("orders_topology").is_file())
            self.assertEqual(
                assets.output_path("orders_topology").read_bytes()[:8],
                b"\x89PNG\r\n\x1a\n",
            )

    def test_matplotlib_topology_fallback_preserves_resource_relationships(self) -> None:
        set_report_language("pt-br")
        self.addCleanup(clear_report_language)
        ns = NamespaceArtifacts(name="orders", root=Path("orders"))
        topology = TopologyResult(
            apps=["frontend", "backend"],
            routes=[
                {
                    "name": "web",
                    "host": "orders.example.com",
                    "service": "frontend-svc",
                    "app": "frontend",
                    "tls": "yes",
                }
            ],
            services=[
                {
                    "name": "frontend-svc",
                    "app": "frontend",
                    "target": "frontend",
                }
            ],
            http_deps=[("frontend", "backend")],
            config_refs=[("frontend", "ConfigMap:settings")],
        )

        dataset = _topology_flowchart(ns, topology, "Orders architecture")

        self.assertIn("route:web", {node.id for node in dataset.nodes})
        self.assertIn("service:frontend-svc", {node.id for node in dataset.nodes})
        self.assertIn(
            ("route:web", "service:frontend-svc"),
            {(edge.source_id, edge.target_id) for edge in dataset.edges},
        )
        self.assertIn(
            ("frontend", "backend"),
            {
                (
                    edge.source_id.removeprefix("app:"),
                    edge.target_id.removeprefix("app:"),
                )
                for edge in dataset.edges
            },
        )

    def test_each_discovered_namespace_gets_its_own_topology_png(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for namespace in ("orders", "billing"):
                (root / namespace / "resources").mkdir(parents=True)
            set_report_language("pt-br")
            self.addCleanup(clear_report_language)

            assets, visualizations = generate_all_visualizations(root)

            self.assertEqual(
                [visualization.namespace for visualization in visualizations],
                ["billing", "orders"],
            )
            for visualization in visualizations:
                self.assertIn("data:image/png;base64,", visualization.topology_md)
                self.assertTrue(
                    assets.output_path(f"{visualization.namespace}_topology").is_file()
                )


if __name__ == "__main__":
    unittest.main()
