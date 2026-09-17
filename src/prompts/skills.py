"""Format skill lifecycle instructions inserted into model context

Functions:
    format_skill_activation - Formats newly activated skill instructions
    format_skill_deactivation - Formats a skill deactivation notice
"""


def format_skill_activation(name: str, body: str) -> str:
    """Format newly activated skill instructions"""
    return (
        f"━━━ SKILL ACTIVATED: {name} ━━━\n"
        "Follow these instructions until deactivation:\n\n"
        f"{body}\n"
        f"━━━ END OF SKILL: {name} ━━━"
    )


def format_skill_deactivation(name: str) -> str:
    """Format a skill deactivation notice"""
    return (
        f"━━━ SKILL DEACTIVATED: {name} ━━━\n"
        f"Skill '{name}' is no longer active. Do not follow its instructions"
    )
