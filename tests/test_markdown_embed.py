"""Tests for PNG base64 embedding in Markdown reports."""

from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from agent.visualization.markdown import embed_markdown_images, image_search_dirs
from agent.visualization.report_postprocess import postprocess_report_file
from agent.i18n import clear_report_language, set_report_language

_MIN_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_ARCH_MD = (
    "## 3. Arquitetura reversa\n\n"
    "![Arquitetura KubeOptix — namespace shiftwise-ai](./report_assets/architecture.png)\n"
)


class MarkdownEmbedTests(unittest.TestCase):
    def test_missing_report_dir_leaves_no_embedded_image(self) -> None:
        """Without report_dir, PNGs under reports/report_assets are not embedded."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "assessment" / "shiftwise-ai"
            report_dir = root / "reports"
            artifacts.mkdir(parents=True)
            (report_dir / "report_assets").mkdir(parents=True)
            (report_dir / "report_assets" / "architecture.png").write_bytes(_MIN_PNG)

            result = embed_markdown_images(
                _ARCH_MD,
                search_dirs=image_search_dirs(artifacts, None),
            )
            self.assertNotIn("data:image/png;base64,", result)

    def test_embeds_png_from_report_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "assessment" / "shiftwise-ai"
            report_dir = root / "reports"
            artifacts.mkdir(parents=True)
            (report_dir / "report_assets").mkdir(parents=True)
            (report_dir / "report_assets" / "architecture.png").write_bytes(_MIN_PNG)

            result = embed_markdown_images(
                _ARCH_MD,
                search_dirs=image_search_dirs(artifacts, report_dir),
            )
            self.assertNotIn("./report_assets/", result)
            self.assertIn("data:image/png;base64,", result)

    def test_postprocess_embeds_real_report_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "assessment" / "shiftwise-ai"
            report_dir = root / "reports"
            artifacts.mkdir(parents=True)
            (report_dir / "report_assets").mkdir(parents=True)
            (report_dir / "report_assets" / "architecture.png").write_bytes(_MIN_PNG)
            report_file = report_dir / "shiftwise-ai.md"
            report_file.write_text(_ARCH_MD)
            set_report_language("pt-br")
            self.addCleanup(clear_report_language)

            result = postprocess_report_file(report_file, artifacts)
            content = report_file.read_text()

            self.assertGreaterEqual(result["embedded"], 1)
            self.assertNotIn("./report_assets/", content)
            self.assertIn("data:image/png;base64,", content)

    def test_postprocess_copies_llm_asset_by_referenced_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            artifacts = root / "assessment" / "shiftwise-ai"
            report_dir = root / "reports"
            artifacts.mkdir(parents=True)
            source_assets = artifacts / "report_assets"
            source_assets.mkdir(parents=True)
            (source_assets / "custom_composition.png").write_bytes(_MIN_PNG)
            report_file = report_dir / "llm-shiftwise-ai.md"
            report_dir.mkdir(parents=True)
            report_file.write_text(
                "## 4. Recursos\n\n"
                "![Composição](./report_assets/custom_composition.png)\n",
                encoding="utf-8",
            )

            postprocess_report_file(report_file, artifacts)
            content = report_file.read_text(encoding="utf-8")
            copied = report_dir / "llm-shiftwise-ai_assets" / "custom_composition.png"

            self.assertTrue(copied.is_file())
            self.assertIn("./llm-shiftwise-ai_assets/custom_composition.png", content)


if __name__ == "__main__":
    unittest.main()
