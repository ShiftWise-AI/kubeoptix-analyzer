from __future__ import annotations

import json
import os
import re
import socket
from collections import Counter
from pathlib import Path
from string import Formatter
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.agent import run_assessment
from agent.config import Settings
from agent.i18n import clear_report_language, set_report_language
from agent.llm import LLMError
from agent.llm_enrichment import enrich
from kubeoptix_core_ai.i18n_messages import MESSAGES, SUPPORTED_LOCALES
from kubeoptix_core_ai.report import i18n


@pytest.fixture
def assessment() -> Path:
    default = Path(__file__).resolve().parents[3] / "treinamento/assessment/applications-lab-2"
    path = Path(os.environ.get("KUBEOPTIX_ISSUE89_ASSESSMENT", str(default)))
    if not path.is_dir():
        pytest.skip("Set KUBEOPTIX_ISSUE89_ASSESSMENT to the applications-lab-2 assessment fixture")
    return path


@pytest.mark.parametrize(
    ("locale", "message"),
    [
        ("pt-BR", "relação causal requer validação"),
        ("en-US", "causal relationship requires validation"),
        ("es-ES", "relación causal requiere validación"),
        ("it-IT", "relazione causale richiede verifica"),
    ],
)
def test_invalid_llm_response_falls_back_without_sending_workload_values(locale, message):
    severity = SimpleNamespace(value="HIGH")
    findings = [
        SimpleNamespace(id="RES-PROBE-001", category="PROBE", rule_id="PROBE-READINESS-MISSING",
                        severity=severity, workload="sensitive-workload-name"),
        SimpleNamespace(id="RES-HPA-001", category="HPA", rule_id="HPA-METRICS",
                        severity=severity, workload="sensitive-workload-name"),
    ]
    bundle = SimpleNamespace(
        analysis=SimpleNamespace(namespace="demo", workloads_analyzed=1, worknodes_considered=1,
                                 findings=findings),
        context=SimpleNamespace(has_runtime_metrics=False),
    )
    response = {
        "executive_overview": "Unverified nginx:latest",
        "risk_correlations": [{"description": "test", "finding_ids": [
            "RES-PROBE-001", "RES-HPA-001",
        ]}] * 3,
        "conclusion_text": "test",
    }
    with patch("agent.llm_enrichment.LLMClient.chat_json", return_value=response) as chat:
        result = enrich(bundle, Settings("mock", "https://mock.invalid", "mock"), locale)
    assert result.status == "unavailable"
    assert result.executive_overview is None
    assert message in result.correlations[0][0]
    request = chat.call_args.args[0][1]["content"]
    assert "sensitive-workload-name" not in request
    assert "PROBE-READINESS-MISSING" in request


def test_offline_pipeline_with_portable_fixture(tmp_path: Path):
    root = tmp_path / "assessment"
    namespace = root / "demo"
    deployments = namespace / "resources" / "deployments.apps"
    deployments.mkdir(parents=True)
    (deployments / "web.yaml").write_text(
        "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n  namespace: demo\n"
        "spec:\n  replicas: 1\n  selector:\n    matchLabels: {app: web}\n"
        "  template:\n    metadata:\n      labels: {app: web}\n    spec:\n"
        "      containers:\n      - name: web\n        image: nginx:1.27\n",
        encoding="utf-8",
    )
    nodes = root / "worknodes"
    nodes.mkdir()
    (nodes / "worker.yaml").write_text(
        "apiVersion: v1\nkind: Node\nmetadata:\n  name: worker\n"
        "status:\n  capacity: {cpu: '4', memory: 8Gi}\n"
        "  allocatable: {cpu: '4', memory: 8Gi}\n",
        encoding="utf-8",
    )
    set_report_language("pt-br")
    try:
        with patch("agent.llm_enrichment.LLMClient") as llm:
            path = run_assessment(
                namespace, Settings("", "", "offline", llm_consent=False), tmp_path / "demo.md",
            )
        llm.assert_not_called()
        report = path.read_text(encoding="utf-8")
        assert "`web`" in report
        assert "RES-PROBE-001" in report
        assert len(re.findall(r"(?m)^## \d+\. ", report)) == 17
        references = re.findall(r"!\[[^\]]*\]\[(fig-[^]]+)\]", report)
        definitions = re.findall(r"(?m)^\[(fig-[^]]+)\]: data:image/png;base64,iVBOR", report)
        assert references and Counter(references) == Counter(definitions)
        assert path.with_name("demo_appendix.md").is_file()
    finally:
        clear_report_language()


@pytest.mark.parametrize("report_language", ["pt-br", "en-us"])
def test_issue_94_sync_preserves_analyzer_boundaries(
    assessment: Path,
    tmp_path: Path,
    report_language: str,
) -> None:
    set_report_language(report_language)

    def fake_json(messages, schema):
        facts = json.loads(messages[1]["content"])
        ids = [item["id"] for item in facts["findings"]]
        description = (
            "A relação causal requer validação."
            if report_language == "pt-br"
            else "The causal relationship requires validation."
        )
        return {
            "executive_overview": (
                "Resumo determinístico enriquecido."
                if report_language == "pt-br"
                else "Enriched deterministic summary."
            ),
            "risk_correlations": [
                {"description": description, "finding_ids": ids[index:index + 2]}
                for index in range(3)
            ],
            "conclusion_text": (
                "Valide os achados e as limitações."
                if report_language == "pt-br"
                else "Validate findings and limitations."
            ),
        }

    try:
        with (
            patch("agent.llm_enrichment.LLMClient.chat_json", side_effect=fake_json),
            patch.object(socket.socket, "connect", side_effect=AssertionError("network disabled")),
        ):
            result = run_assessment(
                assessment,
                Settings(
                    "mock",
                    "https://mock.invalid",
                    "mock",
                    llm_consent=True,
                ),
                tmp_path / "issue-94.md",
            )
        report = result.read_text(encoding="utf-8")
        appendix = result.with_name("issue-94_appendix.md").read_text(encoding="utf-8")
    finally:
        clear_report_language()

    assert re.search(
        r"\| (Parsing errors|Erros de parsing) \| 0 \|",
        report,
    )
    assert "CPU unavailable: replicas unavailable" not in report
    assert "apps/unlabeled workloads/" not in appendix
    assert "apps/workloads sem label/" not in appendix
    assert re.search(r"apps/__no_app__/.*\.yaml", appendix)

    lines = report.splitlines()
    header_index = next(
        index for index, line in enumerate(lines) if line.startswith("| Namespace")
    )
    header = lines[header_index]
    header_values = lines[header_index + 2]
    assert header.count("|") == 8
    assert "`kubeoptix-analyzer`" in header_values
    assert "openai/mock" in header_values
    assert "Local ML" not in report
    assert "ML local" not in header
    assert "Core-AI" not in header
    assert "### 14.1 " in report
    assert "[fig-llm-risk-correlation]" in report

    composition = next(
        line
        for line in report.splitlines()
        if "`application-api`" in line
        and "`application-worker`" in line
        and "`application-guaranteed`" in line
    )
    assert (
        "`applications-lab-2-application` "
        "(2 workloads: `application-api`, `application-worker`)"
    ) in composition
    for name in ("application-guaranteed", "application-job", "application-stateful"):
        assert f"`applications-lab-2-{name}` (1 workload: `{name}`)" in composition
    assert "| `RES-WORKLOAD-" not in report

    secret_row = next(
        line
        for line in report.splitlines()
        if line.startswith("| `RES-SECRET-001") or "`RES-SECRET-001`," in line
    )
    assert "Secret/" in secret_row
    source_ids = re.findall(r"`S-\d+`", secret_row)
    assert source_ids
    assert all(source_id in appendix for source_id in source_ids)

    if report_language == "en-us":
        for marker in (
            "Grupos com um único workload",
            "PVC referenciado",
            "possui 2 pods",
            "dependência interna",
            "Adicionar ",
            "Nós Worker considerados",
        ):
            assert marker not in report
            assert marker not in appendix


def test_shared_message_catalog_has_four_complete_locales() -> None:
    formatter = Formatter()
    expected = {"pt-BR", "en-US", "es-ES", "it-IT"}
    for key, texts in MESSAGES.items():
        translations = dict(zip(SUPPORTED_LOCALES, texts, strict=True))
        assert set(translations) == expected
        placeholders = [
            {name for _, name, _, _ in formatter.parse(text) if name is not None}
            for text in translations.values()
        ]
        assert all(texts)
        assert all(fields == placeholders[0] for fields in placeholders), key


def test_core_report_catalogs_have_four_locale_parity() -> None:
    catalog = i18n.CHARTS_AND_CAPTIONS
    assert set(catalog) == set(SUPPORTED_LOCALES)
    locale_shapes = {
        locale: {
            section: set(messages) if isinstance(messages, dict) else None
            for section, messages in localized.items()
        }
        for locale, localized in catalog.items()
    }
    assert all(shape == locale_shapes["pt-BR"] for shape in locale_shapes.values())
    for source, translations in i18n.REPORT_MESSAGES.items():
        assert isinstance(source, str) and source
        assert isinstance(translations, tuple)
        assert len(translations) == 3
        assert all(isinstance(target, str) and target for target in translations)
    for source, translations in i18n.REPORT_PATTERNS:
        assert isinstance(source, str) and source
        assert len(translations) == 3
        assert all(isinstance(target, str) and target for target in translations)


@pytest.mark.parametrize("mode", ["active", "disabled", "failed"])
def test_offline_assessment_uses_real_core_and_embeds_all_figures(
    assessment: Path, tmp_path: Path, mode: str,
) -> None:
    set_report_language("pt-br")
    calls = []

    def fake_json(messages, schema):
        calls.append(messages)
        facts = json.loads(messages[1]["content"])
        if mode == "failed":
            raise LLMError("simulated failure")
        ids = [item["id"] for item in facts["findings"]]
        assert facts["workloads"] == 8
        assert facts["worker_nodes"] == 1
        assert "data:image" not in messages[1]["content"]
        return {
            "executive_overview": "O assessment identifica riscos nos recursos coletados.",
            "risk_correlations": [
                {"description": "A relação deve ser validada.", "finding_ids": ids[i:i + 2]}
                for i in range(3)
            ],
            "conclusion_text": "Valide os achados e as limitações de métricas.",
        }

    try:
        with (
            patch("agent.llm_enrichment.LLMClient.chat_json", side_effect=fake_json),
            patch.object(socket.socket, "connect", side_effect=AssertionError("network disabled")),
        ):
            result = run_assessment(
                assessment, Settings("mock", "https://mock.invalid", "mock", llm_consent=mode != "disabled"),
                tmp_path / "report.md",
            )
        report = result.read_text(encoding="utf-8")
        appendix = result.with_name("report_appendix.md").read_text(encoding="utf-8")
        assert len(calls) == int(mode != "disabled")
        for forbidden in (
            "write_report_section", "## Visualizações",
            "Distribuição visual calculada a partir dos artefatos analisados",
            "Síntese factual baseada nos dados observados",
        ):
            assert forbidden not in report
        sections = re.split(r"(?m)^## (\d+)\. ", report)
        assert [int(sections[i]) for i in range(1, len(sections), 2)] == list(range(1, 18))
        bodies = {int(sections[i]): sections[i + 1] for i in range(1, len(sections), 2)}
        assert all(
            re.sub(r"(?m)^\s*(?:#+.*|[-]+)\s*$", "", body.split("\n", 1)[1]).strip()
            for body in bodies.values()
        )
        refs = re.findall(r"!\[[^\]]*\]\[(fig-[^]]+)\]", report)
        definitions = re.findall(r"(?m)^\[(fig-[^]]+)\]: data:image/png;base64,iVBOR", report)
        assert refs and Counter(refs) == Counter(definitions)
        assert all(count == 1 for count in Counter(refs).values())
        footer = report[report.index(f"[{definitions[0]}]: data:image/png;base64,"):]
        assert all(re.match(r"^\[fig-[^]]+\]: data:image/png;base64,iVBOR", line)
                   for line in footer.splitlines() if line)
        for section, figure_ids in {
            1: {"fig-findings-pareto"},
            3: {"fig-workload-scorecard", "fig-capacity", "fig-qos"},
            5: {"fig-workload-sizing", "fig-quota-saturation"},
            10: {"fig-network-exposure", "fig-certificate-dashboard"},
            11: {"fig-event-chain"},
            13: {"fig-arch"},
            14: {"fig-llm-risk-correlation"},
        }.items():
            assert figure_ids <= set(re.findall(r"!\[[^\]]*\]\[(fig-[^]]+)\]", bodies[section]))
        assert "fig-proposed-ns-" in bodies[13]
        assert "[fig-certificate-dashboard]" in bodies[10].split("### 10.4", 1)[1]
        assert "[fig-llm-risk-correlation]" in bodies[14].split("### 14.1", 1)[1]
        if mode == "active":
            assert "O assessment identifica riscos nos recursos coletados." in bodies[1]
            assert bodies[14].count("A relação deve ser validada.") == 3
            assert "Valide os achados e as limitações de métricas." in bodies[17]
        for marker in ("RES-CERT-001", "RES-EVENT-001", "RES-NETPOL-001",
                       "Perfil P-01", "FailedGetResourceMetric"):
            assert marker in report
        assert "| artifacts |" not in appendix
        assert "conforme execução" not in appendix
        assert "openai/mock" in report and "openai/mock" in appendix
        appendix_c = appendix.split("## Apêndice C", 1)[1].split("## Apêndice D", 1)[0]
        assert "openai/mock" in appendix_c
        assert list((tmp_path / "report_assets").glob("*.png"))
    finally:
        clear_report_language()
