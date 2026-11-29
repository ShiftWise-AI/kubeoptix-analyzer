from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import clear_report_language, set_report_language
from agent.visualization.kubediagrams import _tune_dot_layout, bundled_config_path
from agent.visualization.png.export_config import layout_profile_for_output
from agent.visualization.report_assets import ReportAssets, collect_topology_manifests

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

    def test_missing_kubediagrams_uses_text_notice_not_matplotlib_image(self) -> None:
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

            self.assertIsNone(engine)
            self.assertIn("gerar o diagrama", markdown)
            self.assertFalse(assets.output_path("orders_topology").exists())


if __name__ == "__main__":
    unittest.main()
