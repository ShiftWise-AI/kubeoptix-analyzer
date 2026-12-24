"""Pós-processamento de relatórios Markdown (embed PNG + limpeza)."""

from __future__ import annotations

import re
from pathlib import Path

from agent.visualization.pregenerate import (
    embedded_image_count,
    finalize_report_markdown,
    generate_all_visualizations,
)

_STRAY_SCRIPT_NAMES = frozenset({"generate_assets.py", "generate_charts.py", "render_assets.py"})


def cleanup_stray_report_scripts(report_dir: Path) -> list[str]:
    """Remove scripts .py criados pelo LLM no diretório de relatórios."""
    removed: list[str] = []
    if not report_dir.is_dir():
        return removed
    for path in report_dir.glob("*.py"):
        if path.name in _STRAY_SCRIPT_NAMES or path.name.startswith("generate_"):
            path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed


def postprocess_report_file(
    report_file: Path,
    artifacts_dir: Path,
) -> dict[str, int | list[str]]:
    """Embute PNGs como base64 no .md e remove scripts espúrios do diretório de reports."""
    report_file = report_file.resolve()
    artifacts_dir = artifacts_dir.resolve()
    report_dir = report_file.parent

    if not report_file.is_file():
        return {"embedded": 0, "removed_scripts": []}

    if report_file.stem.startswith("llm-"):
        generate_all_visualizations(artifacts_dir)
        namespace = report_file.stem[len("llm-"):]
        assets_dir = report_dir / f"llm-{namespace}_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        source_assets = artifacts_dir / "report_assets"
        content = report_file.read_text(encoding="utf-8")
        referenced_pngs = set(re.findall(r"\./report_assets/([^)\s]+\.png)", content))
        if source_assets.is_dir():
            for source in sorted(source_assets.iterdir()):
                if (
                    source.is_file()
                    and not source.is_symlink()
                    and source.suffix.lower() == ".png"
                    and source.name in referenced_pngs
                ):
                    (assets_dir / source.name).write_bytes(source.read_bytes())
        content = re.sub(
            r"\(\./report_assets/([^)]+)\)",
            lambda match: f"(./llm-{namespace}_assets/{match.group(1)})",
            content,
        )
        report_file.write_text(content, encoding="utf-8")
        removed = cleanup_stray_report_scripts(report_dir)
        return {
            "embedded": len(list(assets_dir.glob("*.png"))),
            "removed_scripts": removed,
        }

    _, visualizations = generate_all_visualizations(artifacts_dir)
    content = report_file.read_text(encoding="utf-8")
    final = finalize_report_markdown(
        content,
        artifacts_dir=artifacts_dir,
        report_dir=report_dir,
        visualizations=visualizations,
    )
    report_file.write_text(final, encoding="utf-8")
    removed = cleanup_stray_report_scripts(report_dir)

    return {
        "embedded": embedded_image_count(final),
        "removed_scripts": removed,
    }
