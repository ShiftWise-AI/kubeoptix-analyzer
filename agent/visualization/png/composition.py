"""Gráficos de composição em PNG (drawsvg + resvg-py)."""

from __future__ import annotations

from math import cos, pi, sin
from pathlib import Path

import drawsvg
from resvg_py import svg_to_bytes

from agent.i18n import t
from agent.visualization.models import CompositionDataset


WHITE = "#FFFFFF"
COLORS = ("#2563EB", "#0D9488", "#7C3AED", "#475569", "#D97706", "#0284C7", "#16A34A")


def ellipsize(text: str, max_chars: int) -> str:
    text = str(text).strip()
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 1)].rstrip() + "..."


def render_composition_png(dataset: CompositionDataset, output_path: Path) -> None:
    width, height = 1400, 520
    drawing = drawsvg.Drawing(width, height, origin=(0, 0))
    drawing.append(drawsvg.Rectangle(0, 0, width, height, fill=WHITE))
    drawing.append(drawsvg.Text(
        ellipsize(dataset.title, 100), 18, 32, 44,
        font_family="DejaVu Sans", font_weight="bold", fill="#0F172A",
    ))

    slices = tuple(dataset.slices)
    total = sum(item.value for item in slices)
    if not slices or total <= 0:
        drawing.append(drawsvg.Text(
            t("chart.empty"), 14, width / 2, height / 2,
            font_family="DejaVu Sans", text_anchor="middle", fill="#64748B",
        ))
    else:
        cx, cy, outer, inner = 390.0, 290.0, 190.0, 118.0
        angle = -pi / 2
        for index, item in enumerate(slices):
            sweep = 2 * pi * item.value / total
            end = angle + sweep
            x1, y1 = cx + outer * cos(angle), cy + outer * sin(angle)
            x2, y2 = cx + outer * cos(end), cy + outer * sin(end)
            ix1, iy1 = cx + inner * cos(end), cy + inner * sin(end)
            ix2, iy2 = cx + inner * cos(angle), cy + inner * sin(angle)
            large = 1 if sweep > pi else 0
            path = drawsvg.Path(
                fill=COLORS[index % len(COLORS)],
                stroke=WHITE,
                stroke_width=2,
            )
            path.M(x1, y1).A(outer, outer, 0, large, 1, x2, y2)
            path.L(ix1, iy1).A(inner, inner, 0, large, 0, ix2, iy2).Z()
            drawing.append(path)
            angle = end

        drawing.append(drawsvg.Text(
            str(int(total) if float(total).is_integer() else f"{total:.1f}"),
            28, cx, cy + 10,
            font_family="DejaVu Sans Mono", text_anchor="middle",
            dominant_baseline="middle", fill="#0F172A",
        ))

        legend_x = 650
        for index, item in enumerate(slices):
            y = 120 + index * 54
            drawing.append(drawsvg.Rectangle(
                legend_x, y - 12, 24, 24, rx=6, ry=6,
                fill=COLORS[index % len(COLORS)],
            ))
            pct = 100 * item.value / total
            label = ellipsize(item.label, 34)
            drawing.append(drawsvg.Text(
                f"{label}  —  {item.value:g}  ({pct:.1f}%)",
                13, legend_x + 40, y + 6,
                font_family="DejaVu Sans", fill="#334155",
            ))

    svg = drawing.as_svg()
    png = svg_to_bytes(svg_string=svg, background=WHITE, width=width, height=height)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(png)
