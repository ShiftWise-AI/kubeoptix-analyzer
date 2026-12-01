"""Required report section detection for localized LLM output."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from agent.i18n import t

REQUIRED_SECTION_KEYS = (
    "executive",
    "inventory",
    "architecture",
    "resources",
    "observability",
    "findings",
    "recommendations",
)
CURSOR_REQUIRED_SECTION_KEYS = (
    "executive",
    "inventory",
    "architecture",
    "resources",
    "observability",
    "configmaps",
    "action_plan",
    "references",
)


def _normalize_heading(value: str) -> str:
    value = re.sub(r"^\s*#{1,6}\s*", "", value.strip())
    value = re.sub(r"^\s*\d+[.)]\s*", "", value)
    value = value.strip("*_` ")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"\s+", " ", value).strip().lower()


def _section_matches(title: str, body: str, key: str) -> bool:
    expected = _normalize_heading(t(f"prompt.section.{key}"))
    candidates = [title]
    candidates.extend(
        line.strip()
        for line in body.splitlines()
        if re.match(r"^\s{0,3}(?:#{1,6}\s+|\d+[.)]\s+)", line)
    )
    for candidate in candidates:
        normalized = _normalize_heading(candidate)
        if normalized == expected or normalized.startswith(f"{expected} "):
            return True
    return False


def missing_required_sections(
    sections: Sequence[tuple[str, str]],
    required_keys: Sequence[str] = REQUIRED_SECTION_KEYS,
) -> list[str]:
    """Return required section keys not represented by a title or Markdown heading."""
    return [
        key
        for key in required_keys
        if not any(_section_matches(title, body, key) for title, body in sections)
    ]


def find_report_section(
    sections: Sequence[tuple[str, str]],
    key: str,
) -> int | None:
    """Find a required section by its localized title or a heading in its body."""
    return next(
        (
            index
            for index, (title, body) in enumerate(sections)
            if _section_matches(title, body, key)
        ),
        None,
    )


def markdown_report_section_body(content: str, key: str) -> str | None:
    """Return a Markdown section body, bounded by the next heading at its level."""
    lines = content.splitlines()
    heading_pattern = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
    for index, line in enumerate(lines):
        match = heading_pattern.match(line)
        if match is None or not _section_matches(match.group(2), "", key):
            continue
        level = len(match.group(1))
        end = next(
            (
                later
                for later in range(index + 1, len(lines))
                if (next_heading := heading_pattern.match(lines[later])) is not None
                and len(next_heading.group(1)) <= level
            ),
            len(lines),
        )
        return "\n".join(lines[index + 1 : end])
    return None


def append_to_markdown_report_section(content: str, key: str, block: str) -> str:
    """Append a Markdown block inside a required section, if that section exists."""
    lines = content.splitlines()
    heading_pattern = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
    for index, line in enumerate(lines):
        match = heading_pattern.match(line)
        if match is None or not _section_matches(match.group(2), "", key):
            continue
        level = len(match.group(1))
        end = next(
            (
                later
                for later in range(index + 1, len(lines))
                if (next_heading := heading_pattern.match(lines[later])) is not None
                and len(next_heading.group(1)) <= level
            ),
            len(lines),
        )
        lines[end:end] = ["", block.strip(), ""]
        return "\n".join(lines).rstrip() + "\n"
    return content
