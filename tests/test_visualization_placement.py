from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from agent.i18n import clear_report_language, set_report_language, t
from agent.tools.visualization import build_visualization_tools
from agent.visualization.pregenerate import (
    NamespaceVisualizations,
    append_missing_visualizations,
    append_visualizations_to_markdown,
    format_visualization_metadata,
)
from agent.visualization.report_assets import ReportAssets
from agent.report_sections import markdown_report_section_body


def _image(label: str) -> str:
    return f"![{label}](data:image/png;base64,{label})"


class VisualizationPlacementTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

    def test_visualization_metadata_omits_large_image_contents(self) -> None:
        image_contents = "![topology](data:image/png;base64," + "A" * 449724 + ")"
        viz = NamespaceVisualizations(
            "alpha", image_contents, "<svg>" + "B" * 449724 + "</svg>", "", "", "",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = ReportAssets(root / "report_assets")
            path = assets.output_path("alpha_topology")
            Image.new("RGB", (16, 8)).save(path)
            tools = {tool.name: tool for tool in build_visualization_tools(root, assets, [viz])}
            outputs = [
                format_visualization_metadata([viz], assets),
                tools["list_visualizations"].run(),
            ]
            with patch(
                "agent.tools.visualization.generate_all_visualizations",
                return_value=(assets, [viz]),
            ):
                outputs.append(tools["regenerate_visualizations"].run())
            for output in outputs:
                self.assertLess(len(output), 4096)
                self.assertNotIn("base64", output)
                self.assertNotIn("<svg", output)
                self.assertNotIn(str(root), output)
            figures = json.loads(outputs[1])["figures"]
            self.assertEqual(figures[0], {
                "namespace": "alpha",
                "id": "alpha_topology",
                "filename": "alpha_topology.png",
                "path": "report_assets/alpha_topology.png",
                "size_bytes": path.stat().st_size,
                "width": 16,
                "height": 8,
                "status": "ready",
            })
            self.assertEqual(figures[1]["status"], "missing")
            self.assertIsNone(figures[1]["size_bytes"])
            self.assertIsNone(figures[1]["width"])
            self.assertEqual(
                json.loads(format_visualization_metadata([], assets)),
                {"figures": []},
            )

    def test_missing_namespace_diagrams_are_added_inside_section_three(self) -> None:
        first = NamespaceVisualizations(
            "alpha",
            _image("alpha-topology"),
            _image("alpha-memory"),
            _image("alpha-cpu"),
            _image("alpha-errors-app"),
            _image("alpha-errors-category"),
        )
        second = NamespaceVisualizations(
            "beta",
            _image("beta-topology"),
            _image("beta-memory"),
            _image("beta-cpu"),
            _image("beta-errors-app"),
            _image("beta-errors-category"),
        )
        sections = [
            ("3. Arquitetura reversa", f"Diagrama existente\n\n{first.topology_md}"),
            ("4. Recursos de CPU e memória", "Recursos."),
            ("5. Observabilidade", "Logs."),
        ]

        updated = append_missing_visualizations(sections, [first, second])
        architecture = next(body for title, body in updated if title.startswith("3."))

        self.assertIn("alpha-topology", architecture)
        self.assertIn("beta-topology", architecture)
        self.assertNotIn("beta-topology", next(
            body for title, body in updated if title.startswith("4.")
        ))

    def test_markdown_finalizer_adds_each_namespace_diagram_even_if_one_exists(self) -> None:
        first = NamespaceVisualizations(
            "alpha",
            _image("alpha-topology"),
            "",
            "",
            "",
            "",
        )
        second = NamespaceVisualizations(
            "beta",
            _image("beta-topology"),
            "",
            "",
            "",
            "",
        )
        report = (
            "# Relatório\n\n"
            "## 3. Arquitetura reversa\n\n"
            f"{first.topology_md}\n\n"
            "## 4. Recursos de CPU e memória\n\nRecursos.\n\n"
            "## 5. Observabilidade / análise de logs\n\nLogs.\n"
        )

        updated = append_visualizations_to_markdown(report, [first, second])
        architecture = markdown_report_section_body(updated, "architecture")

        self.assertIsNotNone(architecture)
        self.assertIn("alpha-topology", architecture)
        self.assertIn("beta-topology", architecture)
        self.assertNotIn("## Visualizações", updated)
        self.assertIn(t("viz.ns_architecture", namespace="beta"), architecture)

    def test_llm_section_replaces_duplicate_pregenerated_section(self) -> None:
        pregenerated = NamespaceVisualizations(
            "alpha",
            _image("alpha-topology"),
            _image("alpha-memory"),
            "",
            "",
            "",
        )
        llm = NamespaceVisualizations(
            "llm",
            "",
            "",
            "",
            "",
            "",
            llm_sections={
                "architecture": [
                    "### Orders architecture\n\n![Orders](report_assets/orders_architecture.png)",
                ],
            },
        )

        sections = [
            ("3. Arquitetura reversa", "Arquitetura"),
            ("4. Recursos de CPU e memória", "Recursos"),
        ]
        updated = append_missing_visualizations(sections, [pregenerated, llm])

        architecture = next(body for title, body in updated if title.startswith("3."))
        self.assertIn("orders_architecture", architecture)
        self.assertNotIn("alpha-topology", architecture)


if __name__ == "__main__":
    unittest.main()
