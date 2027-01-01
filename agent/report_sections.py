"""Required report section detection for localized LLM output."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from agent.i18n import t

REQUIRED_SECTION_KEYS = (
    "executive",
    "action_plan",
    "architecture",
    "inventory",
    "resources",
    "configmaps",
    "observability",
    "references",
)

CONTRACT_SECTION_KEYS = (
    "executive",
    "scope",
    "namespace_overview",
    "inventory",
    "resources",
    "availability",
    "scheduling",
    "storage",
    "exposure",
    "security",
    "observability",
    "operators",
    "architecture",
    "findings",
    "action_plan",
    "limitations",
    "conclusion",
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
        if re.match(r"^\s{0,3}#{1,2}\s+", line)
    )
    for candidate in candidates:
        normalized = _normalize_heading(candidate)
        if normalized and (
            normalized == expected
            or normalized.startswith(f"{expected} ")
            or (
                key in {"architecture", "inventory"}
                and len(normalized.split()) >= 1
                and expected.startswith(f"{normalized} ")
            )
        ):
            return True
    return False


def missing_required_sections(
    sections: Sequence[tuple[str, str]],
    required_keys: Sequence[str] = REQUIRED_SECTION_KEYS,
) -> list[str]:
    """Return required section keys not represented by a title or Markdown heading."""
    def has_content(title: str, body: str, key: str) -> bool:
        if not _section_matches(title, body, key):
            return False
        if not _section_matches(title, "", key):
            if any(_section_matches(title, "", other) for other in required_keys):
                return False
            if sum(
                _section_matches("", body, other) for other in required_keys
            ) != 1:
                return False
            extracted = markdown_report_section_body(body, key)
            body = extracted if extracted is not None else ""
        return any(
            line.strip() and not re.match(r"^\s*#{1,6}\s+", line)
            for line in body.splitlines()
        )

    return [
        key
        for key in required_keys
        if not any(has_content(title, body, key) for title, body in sections)
    ]


def find_report_section(
    sections: Sequence[tuple[str, str]],
    key: str,
) -> int | None:
    """Find a required section by its localized title or a heading in its body."""
    for index, (title, _) in enumerate(sections):
        if _section_matches(title, "", key):
            return index
    for index, (title, body) in enumerate(sections):
        if any(_section_matches(title, "", other) for other in REQUIRED_SECTION_KEYS):
            continue
        matching = [other for other in REQUIRED_SECTION_KEYS if _section_matches("", body, other)]
        if matching == [key]:
            return index
    return None


def markdown_report_section_body(content: str, key: str) -> str | None:
    """Return a Markdown section body, bounded by the next heading at its level."""
    lines = content.splitlines()
    heading_pattern = re.compile(r"^(#{1,2})\s+(.+?)\s*$")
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
    heading_pattern = re.compile(r"^(#{1,2})\s+(.+?)\s*$")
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
