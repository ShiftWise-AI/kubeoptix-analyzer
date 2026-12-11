from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import clear_report_language, set_report_language, t
from agent.tools.visualization import build_visualization_tools
from agent.visualization.report_assets import ReportAssets


class ProposedTopologyTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

    def test_proposed_diagram_uses_only_selected_applications(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = NamespaceArtifacts(name="source", root=root)
            assets = ReportAssets(root / "assets")
            topology = TopologyResult(
                apps=["api", "web"],
                routes=[
                    {
                        "app": "api",
                        "name": "api-route",
                        "host": "api.example",
                        "service": "api-service",
                        "tls": "yes",
                    }
                ],
                services=[
                    {"app": "api", "name": "api-service", "target": "api"},
                    {"app": "web", "name": "web-service", "target": "web"},
                ],
                http_deps=[("api", "web"), ("web", "api")],
                config_refs=[("api", "ConfigMap:api-config"), ("web", "Secret:web-secret")],
            )
            with (
                patch("agent.tools.visualization.discover_namespaces", return_value=[source]),
                patch("agent.tools.visualization.list_apps", return_value=["api", "web"]),
                patch("agent.tools.visualization.analyze_topology", return_value=topology),
                patch.object(
                    assets,
                    "render_topology",
                    return_value=("![diagram](data:image/png;base64,abc)", "matplotlib"),
                ) as render,
            ):
                tool = next(
                    tool
                    for tool in build_visualization_tools(root, assets, [])
                    if tool.name == "render_proposed_topology_diagram"
                )
                result = tool.run(
                    source_namespace="source",
                    proposed_namespace="source-api",
                    applications=["api"],
                )

        proposed, filtered = render.call_args.args[2:]
        self.assertEqual(proposed.name, "source-api")
        self.assertEqual(proposed.deployments, [])
        self.assertEqual(filtered.apps, ["api"])
        self.assertEqual(
            filtered.routes,
            [
                {
                    "app": "api",
                    "name": "api-route",
                    "host": "api.example",
                    "service": "api-service",
                    "tls": "yes",
                }
            ],
        )
        self.assertEqual(
            filtered.services,
            [{"app": "api", "name": "api-service", "target": "api"}],
        )
        self.assertEqual(filtered.http_deps, [("api", "web")])
        self.assertEqual(filtered.config_refs, [("api", "ConfigMap:api-config")])
        self.assertIn("api → web", result)
        self.assertIn("data:image/png;base64,abc", result)

    def test_proposed_diagram_rejects_non_dns_namespace_names(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = next(
                tool
                for tool in build_visualization_tools(
                    root,
                    ReportAssets(root / "assets"),
                    [],
                )
                if tool.name == "render_proposed_topology_diagram"
            )
            result = tool.run(
                source_namespace="source",
                proposed_namespace="../outside",
                applications=["api"],
            )

        self.assertEqual(
            result,
            t("tool.split_invalid_namespace", namespace="../outside"),
        )


if __name__ == "__main__":
    unittest.main()
