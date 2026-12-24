"""Diagramas de fluxo em PNG (drawsvg + resvg-py)."""

from __future__ import annotations

from math import isfinite
from pathlib import Path

import drawsvg
from resvg_py import svg_to_bytes

from agent.i18n import t
from agent.visualization.models import FlowchartDataset


THEME = {
    "canvas": "#FFFFFF",
    "surface": "#F8FAFC",
    "rail": "#F1F5F9",
    "border": "#CBD5E1",
    "primary": "#0F172A",
    "secondary": "#334155",
    "muted": "#64748B",
    "cpu": "#2563EB",
    "route": "#7C3AED",
    "config": "#475569",
}


def ellipsize(text: str, max_chars: int) -> str:
    text = str(text).strip()
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 1)].rstrip() + "..."


def wrap_text_lines(text: str, max_chars_per_line: int) -> list[str]:
    words = str(text).split()
    if not words:
        return [""]
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= max_chars_per_line:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word[:max_chars_per_line]
    if current:
        lines.append(current)
    return lines


def _text(drawing: drawsvg.Drawing, text: str, fs: int, x: float, y: float, **kwargs: object) -> None:
    drawing.append(drawsvg.Text(str(text), fs, x, y, font_family="DejaVu Sans", **kwargs))


def render_flowchart_png(dataset: FlowchartDataset, output_path: Path) -> None:
    nodes = tuple(dataset.nodes)
    if not nodes:
        width, height = 1400, 360
        drawing = drawsvg.Drawing(width, height, origin=(0, 0))
        drawing.append(drawsvg.Rectangle(0, 0, width, height, fill=THEME["canvas"]))
        _text(drawing, t("chart.empty"), 14, width / 2, height / 2, text_anchor="middle", fill=THEME["muted"])
    else:
        width = 1800 if dataset.direction == "LR" else 1400
        rows = max(1, (len(nodes) + 3) // 4)
        height = max(360, 120 + rows * 110)
        drawing = drawsvg.Drawing(width, height, origin=(0, 0))
        drawing.append(drawsvg.Rectangle(0, 0, width, height, fill=THEME["canvas"]))
        _text(drawing, ellipsize(dataset.title, 110), 18, 32, 44, font_weight="bold", fill=THEME["primary"])

        if dataset.direction == "LR":
            positions = {}
            columns = max(1, (len(nodes) + 3) // 4)
            for index, node in enumerate(nodes):
                column = index // 4
                row = index % 4
                x = 32 + column * ((width - 64) / columns)
                y = 82 + row * 76
                positions[node.id] = (x, y)
        else:
            positions = {}
            columns = min(4, len(nodes))
            for index, node in enumerate(nodes):
                column = index % columns
                row = index // columns
                x = 32 + column * ((width - 64) / columns)
                y = 82 + row * 76
                positions[node.id] = (x, y)

        node_width = 280 if width == 1800 else 300
        node_height = 58
        for node in nodes:
            x, y = positions[node.id]
            if not isfinite(x) or not isfinite(y):
                continue
            fill = THEME["surface"]
            stroke = THEME["config"]
            if node.node_type == "route":
                fill, stroke = "#F5F3FF", THEME["route"]
            elif node.node_type == "workload":
                fill, stroke = "#EFF6FF", THEME["cpu"]
            elif node.node_type == "external":
                fill, stroke = "#F0F9FF", "#0284C7"
            drawing.append(drawsvg.Rectangle(
                x, y, node_width, node_height, rx=10, ry=10,
                fill=fill, stroke=stroke, stroke_width=2,
            ))
            lines = wrap_text_lines(ellipsize(node.label.replace("\n", " "), 32), 32)
            line_y = y + (node_height / 2) + (10 * 0.35) - ((len(lines) - 1) * 12)
            for line in lines:
                _text(drawing, line, 11, x + node_width / 2, line_y, text_anchor="middle", fill=THEME["primary"])
                line_y += 20

        for edge in dataset.edges:
            if edge.source_id not in positions or edge.target_id not in positions:
                continue
            sx, sy = positions[edge.source_id]
            tx, ty = positions[edge.target_id]
            sx += node_width / 2
            sy += node_height / 2
            tx += node_width / 2
            ty += node_height / 2
            drawing.append(drawsvg.Line(
                sx, sy, tx, ty, stroke=THEME["secondary"],
                stroke_width=2, marker_end="url(#arrow)",
            ))

    svg = drawing.as_svg()
    png = svg_to_bytes(svg_string=svg, background=THEME["canvas"], width=width, height=height)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(png)
