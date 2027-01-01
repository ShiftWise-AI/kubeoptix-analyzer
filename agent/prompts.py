"""System prompts for the OCP assessment agent."""

from __future__ import annotations

import json
from typing import Any

from agent.i18n import t


def build_system_prompt() -> str:
    from agent.report_sections import CONTRACT_SECTION_KEYS

    sections = "\n".join(
        f"{index}. {t(f'prompt.section.{key}')}"
        for index, key in enumerate(CONTRACT_SECTION_KEYS, start=1)
    )
    return (
        f"{t('prompt.system')}\n\n"
        f"{t('prompt.report_contract')}\n\n"
        f"{sections}\n\n"
        f"{t('prompt.structured_contract')}"
    )


def build_user_prompt(
    artifacts_dir: str,
    inventory: str,
    visualization_catalog: str = "",
) -> str:
    viz_block = ""
    if visualization_catalog.strip():
        viz_block = (
            f"\n\n{t('prompt.viz_preface')}\n"
            f"{visualization_catalog}\n"
        )
    return (
        f"{t('prompt.user_artifacts', path=artifacts_dir)}\n\n"
        f"{t('prompt.user_inventory')}\n{inventory}\n"
        f"{viz_block}\n"
        f"{t('prompt.user_closing')}"
    )


def build_enrichment_messages(
    fact_payload: dict[str, Any],
    schema: dict[str, Any],
) -> list[dict[str, Any]]:
    system = (
        build_system_prompt()
        + "\n\nJSON Schema:\n"
        + json.dumps(schema, ensure_ascii=False)
    )
    user = (
        "AssessmentFactModel JSON (Secret values and credentials excluded):\n"
        + json.dumps(fact_payload, ensure_ascii=False)
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
