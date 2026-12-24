"""Visualizações PNG para relatórios Markdown (matplotlib + KubeDiagrams)."""

from agent.visualization.markdown import (
    embedded_markdown_image,
    embed_markdown_images,
    markdown_image,
)
from agent.visualization.report_assets import ReportAssets
from agent.visualization.specification import (
    SPECIFICATION_VERSION,
    VisualizationSpecError,
    validate_visualization_spec,
    visualization_spec_schema,
)

__all__ = [
    "ReportAssets",
    "SPECIFICATION_VERSION",
    "VisualizationSpecError",
    "embedded_markdown_image",
    "embed_markdown_images",
    "markdown_image",
    "validate_visualization_spec",
    "visualization_spec_schema",
]
