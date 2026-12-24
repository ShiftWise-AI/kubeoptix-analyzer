"""Safe PNG rendering for validated LLM visualization specifications."""

from __future__ import annotations

from collections import defaultdict, deque
from pathlib import Path
from typing import Mapping

import drawsvg
from PIL import Image
from resvg_py import svg_to_bytes


WHITE = "#FFFFFF"
MARGIN = 48

THEME = {
    "canvas": "#FFFFFF",
    "surface": "#F8FAFC",
    "rail": "#F1F5F9",
    "border": "#CBD5E1",
    "grid": "#E2E8F0",
    "primary": "#0F172A",
    "secondary": "#334155",
    "muted": "#64748B",
    "critical": "#DC2626",
    "high": "#EA580C",
    "medium": "#D97706",
    "info": "#0284C7",
    "healthy": "#16A34A",
    "cpu": "#2563EB",
    "memory": "#0D9488",
    "route": "#7C3AED",
    "config": "#475569",
}


def ellipsize(text: str, max_chars: int) -> str:
    text = str(text).strip()
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 1)].rstrip() + "..."


def wrap_text_lines(text: str, max_chars_per_line: int) -> list[str]:
    text = str(text).strip()
    if not text:
        return [""]
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = word if not current else f"{current} {word}"
        if len(candidate) <= max_chars_per_line:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = ellipsize(word, max_chars_per_line)
    if current:
        lines.append(current)
    return lines


class VisualizationRenderError(ValueError):
    pass


def _text_box(text: str, font_size: int = 12) -> tuple[float, float]:
    lines = str(text).splitlines() or [""]
    width = max((len(line) for line in lines), default=1) * font_size * 0.62
    height = len(lines) * font_size * 1.25
    return max(width + 32, 160), max(height + 28, 64)


def _layout(
    elements: list[dict],
    relationships: list[dict],
    direction: str,
    element_sizes: Mapping[str, tuple[float, float]],
) -> tuple[dict[str, tuple[float, float]], int, int]:
    ids = [element["id"] for element in elements]
    if not ids:
        return {}, 800, 360

    indegree = {element_id: 0 for element_id in ids}
    adjacency: dict[str, list[str]] = defaultdict(list)
    for relationship in relationships:
        source = relationship["source"]
        target = relationship["target"]
        if source in indegree and target in indegree:
            adjacency[source].append(target)
            indegree[target] += 1

    layers: dict[str, int] = {}
    queue = deque(element_id for element_id, degree in indegree.items() if degree == 0)
    if not queue:
        queue = deque(ids[:1])
    while queue:
        current = queue.popleft()
        for target in adjacency[current]:
            layers[target] = max(layers.get(target, 0), layers.get(current, 0) + 1)
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    for index, element_id in enumerate(ids):
        layers.setdefault(element_id, index % 3)

    element_by_id = {element["id"]: element for element in elements}
    positions: dict[str, tuple[float, float]] = {}
    if direction == "TB":
        columns = min(6, len(ids))
        rows = (len(ids) + columns - 1) // columns
        column_width = max((element_sizes[element_id][0] for element_id in ids), default=160) + 24
        row_height = max((element_sizes[element_id][1] for element_id in ids), default=64) + 42
        width = max(800, int(MARGIN * 2 + columns * column_width))
        height = max(360, int(MARGIN * 2 + 88 + rows * row_height))
        cursor = MARGIN + 24
        for index, element_id in enumerate(ids):
            column = index % columns
            row = index // columns
            if column == 0:
                cursor = MARGIN + 24
            positions[element_id] = (
                cursor,
                MARGIN + 88 + row * row_height,
            )
            cursor += column_width
    else:
        columns = (len(ids) + 3) // 4
        rows = min(4, len(ids))
        column_width = max((element_sizes[element_id][0] for element_id in ids), default=160) + 24
        row_height = max((element_sizes[element_id][1] for element_id in ids), default=64) + 42
        width = max(800, int(MARGIN * 2 + columns * column_width))
        height = max(360, int(MARGIN * 2 + 88 + rows * row_height))
        for index, element_id in enumerate(ids):
            column = index // 4
            row = index % 4
            positions[element_id] = (
                MARGIN + 24 + column * column_width,
                MARGIN + 88 + row * row_height,
            )

    if len(positions) != len(element_by_id):
        raise VisualizationRenderError("layout: invalid or unresolved element positions")
    return positions, int(width), int(height)


def validate_layout_bounds(
    positions: Mapping[str, tuple[float, float]],
    width: int,
    height: int,
    element_sizes: Mapping[str, tuple[float, float]] | None = None,
) -> None:
    if width <= 0 or height <= 0:
        raise VisualizationRenderError("layout: width and height must be positive")
    if not isfinite_layout(width, height):
        raise VisualizationRenderError("layout: width and height must be finite")
    for element_id, (x, y) in positions.items():
        node_width, node_height = (
            element_sizes[element_id] if element_sizes and element_id in element_sizes else (160, 64)
        )
        if x < MARGIN or y < MARGIN or x + node_width > width - MARGIN or y + node_height > height - MARGIN:
            raise VisualizationRenderError(
                f"layout: element {element_id!r} exceeds canvas bounds"
            )


def isfinite_layout(width: int, height: int) -> bool:
    return 1 <= width <= 20000 and 1 <= height <= 20000


def render_specification_png(
    visualization: Mapping,
    output_path: Path,
) -> None:
    elements = list(visualization["elements"])
    relationships = list(visualization["relationships"])
    values = list(visualization["values"])
    layout = visualization["layout"]

    element_sizes = {
        str(element["id"]): _text_box(str(element["label"]))
        for element in elements
    }
    positions, width, height = _layout(
        elements,
        relationships,
        layout["direction"],
        element_sizes,
    )
    values_top = height
    if values:
        height += MARGIN + len(values) * 34

    drawing = drawsvg.Drawing(width, height, origin=(0, 0))
    drawing.append(drawsvg.Rectangle(0, 0, width, height, fill=WHITE))
    drawing.append(drawsvg.Text(
        str(visualization["title"]),
        16,
        MARGIN,
        MARGIN + 18,
        fill="#151515",
        font_weight="bold",
    ))

    for element in elements:
        x, y = positions[element["id"]]
        node_width, node_height = _text_box(str(element["label"]))
        drawing.append(drawsvg.Rectangle(
            x,
            y,
            node_width,
            node_height,
            rx=8,
            ry=8,
            fill="#FFFFFF",
            stroke="#C9190B",
            stroke_width=2,
        ))
        drawing.append(drawsvg.Text(
            str(element["label"]),
            11,
            x + node_width / 2,
            y + node_height / 2,
            text_anchor="middle",
            dominant_baseline="middle",
            fill="#151515",
        ))

    validate_layout_bounds(positions, width, height, element_sizes)

    for relationship in relationships:
        source = relationship["source"]
        target = relationship["target"]
        if source not in positions or target not in positions:
            raise VisualizationRenderError(
                f"layout: relationship references unknown element {source!r} or {target!r}"
            )
        sx, sy = positions[source]
        tx, ty = positions[target]
        sw, sh = element_sizes[source]
        tw, th = element_sizes[target]
        drawing.append(drawsvg.Line(
            sx + sw / 2,
            sy + sh / 2,
            tx + tw / 2,
            ty + th / 2,
            stroke="#4D4D4D",
            stroke_width=1.5,
        ))
        if relationship.get("label"):
            drawing.append(drawsvg.Text(
                str(relationship["label"]),
                9,
                (sx + tx) / 2,
                (sy + ty) / 2,
                text_anchor="middle",
                fill="#4D4D4D",
            ))

    if values:
        bar_x = MARGIN
        bar_width = width - MARGIN * 2
        max_value = max((float(value["value"]) for value in values), default=1.0)
        y = values_top + MARGIN + 18
        for value in values:
            numeric = float(value["value"])
            fill = "#0066CC"
            drawing.append(drawsvg.Text(
                f"{value['label']}: {numeric:g} {value['unit']}",
                10,
                bar_x,
                y - 4,
                fill="#151515",
            ))
            scaled = 0.0 if max_value <= 0 else bar_width * numeric / max_value
            drawing.append(drawsvg.Rectangle(
                bar_x,
                y,
                scaled,
                18,
                rx=4,
                ry=4,
                fill=fill,
            ))
            y += 34

    svg = drawing.as_svg()
    png = svg_to_bytes(
        svg_string=svg,
        background=WHITE,
        width=width,
        height=height,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(png)

    with Image.open(output_path) as image:
        image.load()
        if image.format != "PNG":
            raise VisualizationRenderError("layout: renderer did not produce PNG")
        if image.size != (width, height):
            raise VisualizationRenderError("layout: renderer returned incorrect dimensions")
        if image.convert("RGB").getpixel((0, 0)) != (255, 255, 255):
            raise VisualizationRenderError("layout: PNG background is not white")
