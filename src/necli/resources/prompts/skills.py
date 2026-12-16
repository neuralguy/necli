from necli.application.prompts.runtime_events import format_runtime_event


def format_skill_activation(*, instructions: str) -> str:
    """Provide a newly activated skill as a runtime user event"""
    return format_runtime_event(
        kind="skill_activated",
        content=f"Follow these instructions until deactivation:\n\n{instructions}",
    )


def format_skill_deactivation(name: str) -> str:
    """Mark deactivated skill instructions as obsolete."""
    return format_runtime_event(
        "skill_deactivated", f"Skill '{name}' is no longer active. Do not follow its instructions",
    )
