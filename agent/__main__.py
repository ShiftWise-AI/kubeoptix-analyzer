"""CLI: python -m agent --artifacts ./folder [--report path]."""

from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

from dotenv import load_dotenv

from agent.config import validate_llm_env
from agent.logging_config import configure_logging
from agent.system_settings import SettingsLoadError, load_runtime_settings

_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_ROOT / ".env")
logger = logging.getLogger("agent.cli")


def _report_stats(path: Path) -> None:
    content = path.read_text(encoding="utf-8")
    embedded = content.count("data:image/png;base64,")
    relative = len(re.findall(r"!\[[^\]]*\]\([^)]*report_assets[^)]*\)", content))
    print(f"[agent] Report written to: {path}")
    print(f"[agent] Embedded {embedded} PNG image(s) in markdown body")
    if relative:
        print(f"[agent] Warning: {relative} unembedded image reference(s) remain")


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(
        description="OpenShift assessment via the configured LLM provider (ReAct + tools)."
    )
    parser.add_argument(
        "--artifacts",
        "-a",
        required=True,
        help="Directory containing collected artifacts",
    )
    parser.add_argument(
        "--report",
        "-r",
        default=None,
        help=(
            "Output .md file or output directory "
            "(default: <artifacts>/assessment-report.md)"
        ),
    )
    args = parser.parse_args()

    artifacts = Path(args.artifacts)
    report = Path(args.report) if args.report else None

    try:
        logger.debug("Loading runtime settings before assessment")
        load_runtime_settings()
    except SettingsLoadError as exc:
        logger.exception("Failed to load runtime settings")
        raise SystemExit(str(exc)) from exc
    validate_llm_env()

    from agent.agent import run_assessment
    from agent.config import get_settings

    settings = get_settings()
    print(f"[agent] Provider: {settings.llm_provider}")
    print(f"[agent] Model: {settings.llm_model}")
    out = run_assessment(artifacts, settings, report_path=report)
    _report_stats(out)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logger.exception("Assessment failed")
        raise
