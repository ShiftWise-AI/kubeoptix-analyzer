from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent.agent import run_assessment
from agent.config import Settings
from agent.cursor_assess import run_cursor_assessment
from agent.i18n import clear_report_language, set_report_language, t
from agent.report_sections import (
    CURSOR_REQUIRED_SECTION_KEYS,
    REQUIRED_SECTION_KEYS,
    missing_required_sections,
)
from agent.tools.base import FunctionTool
from agent.visualization.report_assets import ReportAssets


_SECTION_KEYS = (
    "executive",
    "inventory",
    "architecture",
    "resources",
    "observability",
    "findings",
    "recommendations",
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
            (f"{index}. {t(f'prompt.section.{key}')}", "")
            for index, key in enumerate(_SECTION_KEYS[:3], start=1)
        ]

        self.assertEqual(
            missing_required_sections(partial),
            list(_SECTION_KEYS[3:]),
        )

        cursor_sections = [
            (f"{index}. {t(f'prompt.section.{key}')}", "")
            for index, key in enumerate(CURSOR_REQUIRED_SECTION_KEYS, start=1)
        ]
        self.assertEqual(
            missing_required_sections(
                cursor_sections,
                required_keys=CURSOR_REQUIRED_SECTION_KEYS,
            ),
            [],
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
        self.assertEqual(
            missing_required_sections(
                [("", report)],
                required_keys=CURSOR_REQUIRED_SECTION_KEYS,
            ),
            list(CURSOR_REQUIRED_SECTION_KEYS),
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
            self.assertEqual(llm.chat.call_count, 4)
            self.assertEqual(missing_required_sections([
                (f"{index}. {t(f'prompt.section.{key}')}", "")
                for index, key in enumerate(_SECTION_KEYS, start=1)
            ]), [])
            for index, key in enumerate(_SECTION_KEYS, start=1):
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

    def test_cursor_assessment_continues_when_report_stops_at_item_three(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "artifacts"
            artifacts.mkdir()
            output = root / "report.md"
            assets = ReportAssets(root / "assets")
            calls = 0
            prompts: list[str] = []
            call_options: list[dict] = []
            nested_manifests = artifacts / "resources" / "other" / "nested"
            nested_manifests.mkdir(parents=True)
            (nested_manifests / "custom-resource.yaml").write_text(
                "apiVersion: example.io/v1\nkind: CustomResource\nmetadata:\n  name: sample\n",
                encoding="utf-8",
            )

            def prompt(prompt_text, options):
                prompts.append(prompt_text)
                call_options.append(options)
                nonlocal calls
                calls += 1
                if calls == 1:
                    section_keys = CURSOR_REQUIRED_SECTION_KEYS[:3]
                    start = 1
                else:
                    section_keys = CURSOR_REQUIRED_SECTION_KEYS[3:]
                    start = 4
                with output.open("a" if calls > 1 else "w", encoding="utf-8") as report:
                    for index, key in enumerate(section_keys, start=start):
                        title = f"{index}. {t(f'prompt.section.{key}')}"
                        report.write(f"\n## {title}\n\nConteúdo verificado.\n")
                return SimpleNamespace(status="completed", result="Report saved")

            sdk = ModuleType("cursor_sdk")
            sdk.Agent = SimpleNamespace(prompt=prompt)
            sdk.AgentOptions = lambda **kwargs: kwargs
            sdk.LocalAgentOptions = lambda **kwargs: kwargs

            with (
                patch.dict(sys.modules, {"cursor_sdk": sdk}),
                patch.dict(os.environ, {"CURSOR_API_KEY": "test-key"}),
                patch(
                    "agent.visualization.pregenerate.generate_all_visualizations",
                    return_value=(assets, []),
                ),
            ):
                result = run_cursor_assessment(artifacts, output)

            self.assertEqual(calls, 2)
            self.assertIn("CustomResource", prompts[0])
            self.assertIn(t("prompt.recursive_manifest_inventory"), prompts[0])
            self.assertIn(str(output.resolve()), prompts[0])
            self.assertEqual(
                call_options[0]["local"]["dirs"],
                [str(output.parent.resolve())],
            )
            report = result.read_text(encoding="utf-8")
            self.assertEqual(
                missing_required_sections(
                    [("", report)],
                    required_keys=CURSOR_REQUIRED_SECTION_KEYS,
                ),
                [],
            )


if __name__ == "__main__":
    unittest.main()
