from __future__ import annotations

import unittest

from agent.i18n import clear_report_language, set_report_language, t
from agent.visualization.pregenerate import (
    NamespaceVisualizations,
    append_missing_visualizations,
    append_visualizations_to_markdown,
)
from agent.report_sections import markdown_report_section_body


def _image(label: str) -> str:
    return f"![{label}](data:image/png;base64,{label})"


class VisualizationPlacementTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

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


if __name__ == "__main__":
    unittest.main()
