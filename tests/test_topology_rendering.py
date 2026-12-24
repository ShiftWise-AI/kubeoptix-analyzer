from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent.analysis.discovery import NamespaceArtifacts
from agent.analysis.topology import TopologyResult
from agent.i18n import clear_report_language, set_report_language
from agent.visualization.png.export_config import layout_profile_for_output
from agent.visualization.pregenerate import generate_all_visualizations
from agent.visualization.report_assets import (
    ReportAssets,
    _topology_flowchart,
)


class TopologyRenderingTests(unittest.TestCase):
    def test_namespace_topology_uses_architecture_layout(self) -> None:
        self.assertEqual(
            layout_profile_for_output(Path("orders_topology.png")),
            "architecture",
        )

    def test_topology_does_not_invoke_installed_external_diagram_tools(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "deployment.yaml"
            manifest.write_text("kind: Deployment\n", encoding="utf-8")
            marker = root / "external-invoked"
            for name in ("kube-diagrams", "dot"):
                executable = root / name
                executable.write_text(
                    f"#!/bin/sh\nprintf invoked > '{marker}'\nexit 1\n",
                    encoding="utf-8",
                )
                executable.chmod(0o755)
            ns = NamespaceArtifacts(name="orders", root=root, deployments=[manifest])
            assets = ReportAssets(assets_dir=Path(tmp) / "report_assets")
            set_report_language("pt-br")
            self.addCleanup(clear_report_language)

            with patch.dict("os.environ", {"PATH": str(root)}):
                markdown, engine = assets.render_topology(
                    "orders_topology",
                    "Architecture — orders",
                    ns,
                    TopologyResult(apps=["api"]),
                )

            self.assertEqual(engine, "matplotlib")
            self.assertFalse(marker.exists())
            self.assertIn("data:image/png;base64,", markdown)
            self.assertTrue(assets.output_path("orders_topology").is_file())
            self.assertEqual(
                assets.output_path("orders_topology").read_bytes()[:8],
                b"\x89PNG\r\n\x1a\n",
            )

    def test_topology_preserves_resource_relationships(self) -> None:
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
