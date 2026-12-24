"""System prompts for the OCP assessment agent."""

from __future__ import annotations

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
        f"{sections}"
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
