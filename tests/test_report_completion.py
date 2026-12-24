from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote

from agent.agent import run_assessment
from agent.config import Settings
from agent.i18n import SUPPORTED_LANGUAGES, clear_report_language, set_report_language, t
from agent.report import ReportBuilder
from agent.prompts import build_system_prompt
from agent.report_sections import (
    REQUIRED_SECTION_KEYS,
    missing_required_sections,
    CONTRACT_SECTION_KEYS,
)
from agent.tools.base import FunctionTool
from agent.tools import build_report_tools
from agent.tools.filesystem import build_filesystem_tools
from agent.tools.logs import build_log_tools
from agent.visualization.report_assets import ReportAssets


_SECTION_KEYS = (
    "executive",
    "action_plan",
    "architecture",
    "inventory",
    "resources",
    "configmaps",
    "observability",
    "references",
)


def _response(*, content=None, tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _section_call(index: int, key: str):
    title = f"{index}. {t(f'prompt.section.{key}')}"
    args = {"title": title, "body": f"## {title}\n\nConteúdo verificado."}
    return SimpleNamespace(
        id=f"call-{index}",
        function=SimpleNamespace(
            name="write_report_section",
            arguments=json.dumps(args),
        ),
    )


class ReportCompletionTests(unittest.TestCase):
    def setUp(self) -> None:
        set_report_language("pt-br")

    def tearDown(self) -> None:
        clear_report_language()

    def test_detects_missing_numbered_sections(self) -> None:
        partial = [
            (f"{index}. {t(f'prompt.section.{key}')}", "Conteúdo.")
            for index, key in enumerate(_SECTION_KEYS[:3], start=1)
        ]

        self.assertEqual(
            missing_required_sections(partial),
            list(_SECTION_KEYS[3:]),
        )

    def test_summary_outline_does_not_count_as_completed_sections(self) -> None:
        report = """\
# Resultado da análise

### Conteúdo
1. Sumário executivo
2. Inventário do namespace / aplicações
3. Arquitetura reversa (com diagrama de topologia)
4. Recursos de CPU e memória
5. Observabilidade
6. ConfigMaps e dados sensíveis
7. Plano de ação
8. Referências

### Destaques
Resumo curto sem as seções detalhadas.
"""

        self.assertEqual(
            missing_required_sections([("", report)]),
            list(REQUIRED_SECTION_KEYS),
        )
    def test_completion_messages_follow_report_language(self) -> None:
        expected = {
            "pt-br": "Limite de iterações",
            "en-us": "Iteration limit",
            "es": "límite de iteraciones",
            "it": "Limite di iterazioni",
        }
        for language, marker in expected.items():
            with self.subTest(language=language):
                set_report_language(language)
                self.assertIn(marker, t("assessment.iteration_limit"))

    def test_agent_continues_after_model_stops_at_item_three(self) -> None:
        responses = [
            _response(tool_calls=[_section_call(i, key) for i, key in enumerate(_SECTION_KEYS[:3], 1)]),
            _response(content="Interrompido após o item 3."),
            _response(tool_calls=[_section_call(i, key) for i, key in enumerate(_SECTION_KEYS[3:], 4)]),
            _response(content="Relatório completo."),
        ]
        llm = SimpleNamespace(chat=Mock(side_effect=responses))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "artifacts"
            artifacts.mkdir()
            assets = ReportAssets(root / "assets")
            output = root / "report.md"

            def build_tools(artifacts_dir, report, max_file_chars, **kwargs):
                _ = (artifacts_dir, max_file_chars, kwargs)

                def write_section(title: str, body: str) -> str:
                    report.add_section(title, body)
                    return "registered"

                return [
                    FunctionTool(
                        name="write_report_section",
                        description="Register a report section",
                        parameters={},
                        handler=write_section,
                    )
                ]

            with (
                patch("agent.agent.generate_all_visualizations", return_value=(assets, [])),
                patch("agent.agent._initial_inventory", return_value="artifacts"),
                patch("agent.agent.build_all_tools", side_effect=build_tools),
                patch("agent.agent.LLMClient", return_value=llm),
            ):
                result = run_assessment(
                    artifacts,
                    Settings("key", "https://llm.example", "model", max_iterations=4),
                    report_path=output,
                )

            report = result.read_text(encoding="utf-8")
            self.assertTrue(output.with_name("report_appendix.md").is_file())
            self.assertEqual(llm.chat.call_count, 4)
            self.assertEqual(missing_required_sections([
                (f"{index}. {t(f'prompt.section.{key}')}", "Conteúdo.")
                for index, key in enumerate(_SECTION_KEYS, start=1)
            ]), [])
            for index, key in enumerate(CONTRACT_SECTION_KEYS, start=1):
                self.assertIn(f"{index}. {t(f'prompt.section.{key}')}", report)
            self.assertNotIn(t("report.incomplete_title"), report)

    def test_iteration_limit_marks_report_incomplete(self) -> None:
        llm = SimpleNamespace(chat=Mock(return_value=_response(content="Parcial.")))

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "artifacts"
            artifacts.mkdir()
            assets = ReportAssets(root / "assets")
            output = root / "report.md"

            with self.assertRaisesRegex(SystemExit, "Análise incompleta"):
                with (
                    patch("agent.agent.generate_all_visualizations", return_value=(assets, [])),
                    patch("agent.agent._initial_inventory", return_value="artifacts"),
                    patch("agent.agent.build_all_tools", return_value=[]),
                    patch("agent.agent.LLMClient", return_value=llm),
                ):
                    run_assessment(
                        artifacts,
                        Settings("key", "https://llm.example", "model", max_iterations=1),
                        report_path=output,
                    )

            report = output.read_text(encoding="utf-8")
            self.assertIn(t("report.incomplete_title"), report)
            self.assertIn("Seções obrigatórias pendentes:", report)
            self.assertIn(t("prompt.section.architecture"), report)

    def test_empty_section_is_missing(self) -> None:
        title = t("prompt.section.executive")
        for body in ("   ", f"## {title}\n\n"):
            self.assertIn("executive", missing_required_sections([(title, body)]))

    def test_headings_inside_another_section_do_not_complete_the_report(self) -> None:
        title = t("prompt.section.executive")
        architecture = t("prompt.section.architecture")
        sections = [(title, f"Summary.\n\n## {architecture}\n\nText.")]
        self.assertIn("architecture", missing_required_sections(sections))

    def test_partial_report_has_no_links_to_missing_sections(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "demo"
            artifacts.mkdir()
            builder = ReportBuilder(artifacts)
            builder.add_section(t("prompt.section.resources"), "Resources.")
            builder.write_bundle(root / "demo.md")
            appendix = (root / "demo_appendix.md").read_text(encoding="utf-8")
            self.assertIn(t("prompt.section.resources"), appendix)
            self.assertNotIn(t("prompt.section.architecture"), appendix)
            self.assertIn(t("report.appendix_empty"), appendix)

    def test_rejects_html_and_mermaid(self) -> None:
        builder = ReportBuilder(Path("/tmp"))
        for body in (
            "<div>text</div>", "```mermaid\ngraph TD\n```",
            '<img src="./missing.png">', "+----+\n| App |\n+----+",
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                builder.add_section("Title", body)
            with self.subTest(tool_body=body), self.assertRaises(ValueError):
                build_report_tools(builder, Path("/tmp"))[0].run(title="Title", body=body)

    def test_artifact_reader_hides_secret_values_in_nested_manifests(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bundle.yaml").write_text(
                "kind: List\nitems:\n"
                "- kind: Secret\n  metadata:\n    name: credentials\n"
                "  data:\n    token: PRIVATE_VALUE\n"
                "  stringData:\n    password: PLAINTEXT_VALUE\n"
                "- kind: ConfigMap\n  metadata:\n    name: settings\n",
                encoding="utf-8",
            )
            tool = next(
                tool for tool in build_filesystem_tools(root, 10000)
                if tool.name == "read_file"
            )
            output = tool.run(path="bundle.yaml")
            self.assertIn("credentials", output)
            self.assertIn("settings", output)
            self.assertNotIn("PRIVATE_VALUE", output)
            self.assertNotIn("PLAINTEXT_VALUE", output)
            (root / "invalid.yaml").write_text(
                "kind: Secret\ndata: [PRIVATE_VALUE", encoding="utf-8"
            )
            with self.assertRaises(ValueError) as invalid:
                tool.run(path="invalid.yaml")
            self.assertNotIn("PRIVATE_VALUE", str(invalid.exception))
            log_tool = build_log_tools(root)[0]
            with self.assertRaises(ValueError):
                log_tool.run(path="bundle.yaml")

    def test_report_and_appendix_are_linked_by_domain_in_all_languages(self) -> None:
        for language in SUPPORTED_LANGUAGES:
            with self.subTest(language=language), TemporaryDirectory() as tmp:
                set_report_language(language)
                root = Path(tmp)
                artifacts = root / "demo"
                deployments = artifacts / "resources" / "deployments"
                deployments.mkdir(parents=True)
                (deployments / "web.yaml").write_text(
                    "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n"
                    "spec:\n  template:\n    spec:\n      containers:\n"
                    "      - name: app\n        resources:\n          requests:\n"
                    "            cpu: 100m\n            memory: 64Mi\n",
                    encoding="utf-8",
                )
                configmaps = artifacts / "resources" / "configmaps"
                configmaps.mkdir()
                (configmaps / "settings.yaml").write_text(
                    "kind: ConfigMap\nmetadata:\n  name: settings\n"
                    "data:\n  password: CONFIG_SECRET_VALUE\n", encoding="utf-8",
                )
                logs = artifacts / "pods-logs"
                logs.mkdir()
                (logs / "web.log").write_text("ERROR LOG_SECRET_VALUE\n", encoding="utf-8")
                secrets = artifacts / "resources" / "secrets"
                secrets.mkdir()
                (secrets / "credential.yaml").write_text(
                    "kind: Secret\ndata:\n  token: PRIVATE_VALUE\n", encoding="utf-8"
                )
                builder = ReportBuilder(artifacts)
                for index, key in reversed(list(enumerate(_SECTION_KEYS, 1))):
                    builder.add_section(
                        f"{index}. {t(f'prompt.section.{key}')}", "Dados disponíveis."
                    )
                output = root / "demo.md"
                builder.write_bundle(output)
                main = output.read_text(encoding="utf-8")
                appendix = (root / "demo_appendix.md").read_text(encoding="utf-8")
                positions = [
                    main.index(f"## {index}. {t(f'prompt.section.{key}')}")
                    for index, key in enumerate(CONTRACT_SECTION_KEYS, 1)
                ]
                self.assertEqual(positions, sorted(positions))
                self.assertIn("demo_appendix.md#", main)
                self.assertIn("demo.md#", appendix)
                for source, target in ((main, appendix), (appendix, main)):
                    headings = {
                        re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
                        for heading in re.findall(r"^## (.+)$", target, re.MULTILINE)
                    }
                    for anchor in re.findall(r"\]\([^)]*\.md#([^)]+)\)", source):
                        self.assertIn(unquote(anchor), headings)
                self.assertIn("resources/deployments/web.yaml", appendix)
                self.assertIn("100m", appendix)
                self.assertIn("64Mi", appendix)
                self.assertIn("settings", appendix)
                self.assertIn("web.log:1", appendix)
                self.assertNotIn("PRIVATE_VALUE", main + appendix)
                self.assertNotIn("CONFIG_SECRET_VALUE", main + appendix)
                self.assertNotIn("LOG_SECRET_VALUE", main + appendix)
                self.assertNotRegex(main + appendix, r"<[A-Za-z/]|```mermaid")
                for index, key in enumerate(_SECTION_KEYS, 1):
                    self.assertIn(f"{index}. {t(f'prompt.section.{key}')}", build_system_prompt())

if __name__ == "__main__":
    unittest.main()
