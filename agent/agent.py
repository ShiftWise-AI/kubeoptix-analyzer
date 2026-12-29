"""Deterministic assessment with optional structured LLM enrichment."""

from __future__ import annotations

import json
import os
from pathlib import Path

from agent.analysis.discovery import discover_namespaces
from agent.config import Settings
from agent.document_package import build_document_package, write_document_manifest
from agent.i18n import get_report_language
from agent.llm_enrichment import enrich, render_correlations
from agent.local_analyze import resolve_report_path
from kubeoptix_core_ai.config import AnalyzerConfig, resolve_worknodes_path
from kubeoptix_core_ai.ml.config import MLConfig
from kubeoptix_core_ai.report.markdown import MarkdownReportGenerator
from kubeoptix_core_ai.report.pipeline import AssessmentPipeline

_LOCALES = {"pt-br": "pt-BR", "en-us": "en-US", "es": "es-ES", "it": "it-IT"}


class _Progress:
    def __init__(self) -> None:
        self.current: str | None = None
        self.processed: set[str] = set()
        self.files_total = 0
        self.files_processed = 0
        self.analysis_label = ""
        self.analysis_current = 0
        self.analysis_total = 0

    def _write(self) -> None:
        path = os.getenv("KUBEOPTIX_PROGRESS_FILE", "").strip()
        if path:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(json.dumps({
                "current_file": self.current, "processed_files": sorted(self.processed),
                "files_total": self.files_total,
                "files_processed": self.files_processed,
                "analysis_label": self.analysis_label,
                "analysis_current": self.analysis_current,
                "analysis_total": self.analysis_total,
            }), encoding="utf-8")
            temporary.replace(target)

    def yamls_identified(self, count: int) -> None:
        self.files_total = count
        self._write()

    def yaml_read_started(self) -> None:
        self._write()

    def yaml_file_started(self, file_path: str) -> None:
        self.current = file_path
        self._write()

    def yaml_file_processed(self, processed: int, total: int) -> None:
        self.files_processed = processed
        self.files_total = total
        if self.current:
            self.processed.add(self.current)
        self._write()

    def yaml_read_finished(self) -> None:
        self.current = None
        self._write()

    def analysis_step(self, step: int, step_count: int, label: str) -> None:
        self.analysis_current = step
        self.analysis_total = step_count
        self.analysis_label = label
        self._write()

    def analysis_finished(self) -> None:
        self._write()


def run_assessment(
    artifacts_dir: Path,
    settings: Settings,
    report_path: Path | None = None,
) -> Path:
    artifacts_dir = artifacts_dir.resolve()
    if not artifacts_dir.is_dir():
        raise SystemExit(f"Invalid artifacts directory: {artifacts_dir}")
    namespaces = discover_namespaces(artifacts_dir)
    if not namespaces:
        raise SystemExit(f"No namespace artifacts found: {artifacts_dir}")
    if len(namespaces) > 1 and report_path is not None and report_path.suffix == ".md":
        raise SystemExit("A directory is required when assessing multiple namespaces.")

    locale = _LOCALES[get_report_language()]
    paths: list[Path] = []
    for namespace in namespaces:
        base = namespace.root.parent
        config = AnalyzerConfig(base, resolve_worknodes_path(base))
        bundle = AssessmentPipeline(config, ml_config=MLConfig(enabled=False)).run(
            namespace.name, enable_ml=False, progress=_Progress(),
        )
        if len(namespaces) == 1:
            dest = resolve_report_path(artifacts_dir, report_path)
        else:
            output_dir = report_path or artifacts_dir
            dest = output_dir.resolve() / f"{namespace.name}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        assets_dir = dest.parent / f"{dest.stem}_assets"
        enrichment = enrich(bundle, settings, locale)
        correlation_block = render_correlations(enrichment, locale, assets_dir)
        appendix_path = dest.with_name(f"{dest.stem}_appendix.md")
        main, appendix = MarkdownReportGenerator(locale).generate_parts(
            bundle,
            assets_dir=assets_dir,
            executive_overview=enrichment.executive_overview,
            risk_correlations=correlation_block,
            conclusion_text=enrichment.conclusion_text,
            llm_provider_model=f"{settings.llm_provider}/{settings.llm_model}",
            llm_status=enrichment.status,
            appendix_filename=appendix_path.name,
        )
        dest.write_text(main, encoding="utf-8")
        appendix_path.write_text(appendix, encoding="utf-8")
        write_document_manifest(build_document_package(dest))
        paths.append(dest)
    return paths[0]
