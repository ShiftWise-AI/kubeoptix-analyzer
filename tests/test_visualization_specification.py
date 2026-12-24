from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image

from agent.i18n import clear_report_language, set_report_language
from agent.tools.visualization import build_visualization_tools
from agent.visualization.pregenerate import visualization_source_inventory
from agent.visualization.report_assets import ReportAssets
from agent.visualization.specification import (
    SPECIFICATION_VERSION,
    VisualizationSpecError,
    validate_visualization_spec,
)
from agent.visualization.spec_renderer import render_specification_png


def valid_spec() -> dict:
    return {
        "contract_version": SPECIFICATION_VERSION,
        "visualizations": [{
            "id": "orders_architecture",
            "type": "namespace_architecture",
            "title": "Orders architecture",
            "section": "architecture",
            "status": "observed",
            "evidence_refs": ["deployments/orders.yaml"],
            "elements": [{
                "id": "app-api",
                "type": "workload",
                "label": "api",
                "evidence_refs": ["deployments/orders.yaml"],
            }],
            "relationships": [],
            "values": [{
                "label": "api replicas",
                "value": 3,
                "unit": "count",
                "evidence_refs": ["deployments/orders.yaml"],
            }],
            "layout": {"direction": "LR", "arrangement": "flowchart"},
        }],
    }


class VisualizationSpecificationTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

    def test_accepts_valid_evidence_backed_spec(self) -> None:
        result = validate_visualization_spec(
            valid_spec(),
            known_evidence_refs={"deployments/orders.yaml"},
        )
        self.assertEqual(result["contract_version"], SPECIFICATION_VERSION)
        self.assertEqual(result["visualizations"][0]["values"][0]["value"], 3.0)

    def test_renders_composition_without_elements_with_white_background(self) -> None:
        payload = valid_spec()
        payload["visualizations"][0]["elements"] = []
        payload["visualizations"][0]["layout"]["arrangement"] = "composition"
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "composition.png"
            result = validate_visualization_spec(payload)
            render_specification_png(result["visualizations"][0], output)
            with Image.open(output) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(image.convert("RGB").getpixel((0, 0)), (255, 255, 255))

    def test_rejects_unknown_evidence_and_malformed_values(self) -> None:
        with self.assertRaises(VisualizationSpecError):
            validate_visualization_spec(
                valid_spec(),
                known_evidence_refs={"deployments/other.yaml"},
            )

        payload = valid_spec()
        payload["visualizations"][0]["values"][0]["value"] = -1
        with self.assertRaises(VisualizationSpecError):
            validate_visualization_spec(payload)

    def test_rejects_proposed_status_mismatch_and_relationship_invented_ids(self) -> None:
        payload = valid_spec()
        payload["visualizations"][0]["status"] = "proposed"
        with self.assertRaises(VisualizationSpecError):
            validate_visualization_spec(payload)

        payload = valid_spec()
        payload["visualizations"][0]["relationships"] = [{
            "source": "missing",
            "target": "missing",
            "type": "depends_on",
            "evidence_refs": ["deployments/orders.yaml"],
        }]
        with self.assertRaises(VisualizationSpecError):
            validate_visualization_spec(payload)

    def test_submit_tool_never_executes_payload(self) -> None:
        with TemporaryDirectory() as tmp:
            assets = ReportAssets(assets_dir=Path(tmp) / "report_assets")
            tools = {
                tool.name: tool
                for tool in build_visualization_tools(Path(tmp), assets, [])
            }
            payload = valid_spec()
            payload["visualizations"][0]["title"] = "__import__('os').system('false')"
            result = tools["submit_visualization_spec"].run(**payload)
            self.assertIn("Especificação", result)

    def test_visualization_inventory_maps_sources_and_sections(self) -> None:
        inventory = visualization_source_inventory([
            type("Viz", (), {
                "namespace": "orders",
                "topology_md": "",
                "memory_chart_md": "",
                "cpu_chart_md": "",
                "errors_by_app_md": "",
                "errors_by_category_md": "",
            })()
        ])
        self.assertEqual(len(inventory), 5)
        self.assertIn("deployments", inventory[0]["source"])
        self.assertEqual(inventory[1]["section"], "resources")


if __name__ == "__main__":
    unittest.main()
