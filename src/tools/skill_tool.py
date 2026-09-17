"""Load a named skill and return its instructions to the calling model.

Functions:
    _subagent_model_catalog - Formats every enabled provider and its configured models
    execute_skill - Loads a validated skill name or reports the available skills
"""

from apis.registry import get_definitions
from config.i18n import t as _i18n
from skills import discover_skills, load_skill
from tools.runtime.models import ToolCall, ToolResult


def _subagent_model_catalog() -> str:
    """Format every enabled provider and its configured models for delegation"""
    lines = [
        "## AVAILABLE SUBAGENT PROVIDERS AND MODELS",
        "Use `model` only when the user explicitly requests a particular model; otherwise omit it for automatic selection",
    ]

    definitions = get_definitions()

    for provider_id, provider in sorted(definitions.items()):
        if not provider.enabled:
            continue

        lines.append(f"- {provider.name} (`{provider_id}`)")

        if not provider.models:
            lines.append("  - No configured models")
            continue

        for model in provider.models:
            lines.append(f"  - `{model.id}` — {model.display_name}")

    return "\n".join(lines)


def execute_skill(call: ToolCall) -> ToolResult:
    """Return the requested skill instructions or a localized not-found result."""
    name = call.args["name"]
    skill = load_skill(name=name)
    if skill is None:
        available = [available_skill.name for available_skill in discover_skills()]
        hint = (
            _i18n(key="skill.available", names=", ".join(available))
            if available
            else _i18n(key="skill.none_installed")
        )
        return ToolResult(
            name="skill",
            status="error",
            command=f"skill {name}",
            output=_i18n(key="skill.not_found", name=name, hint=hint),
            exit_code=1,
        )

    output = f"{_i18n(key='skill.loaded', name=skill.name)}\n\n{skill.body}"

    if skill.name == "subagents":
        output += f"\n\n{_subagent_model_catalog()}"

    return ToolResult(
        name="skill",
        status="ok",
        command=f"skill {name}",
        output=output,
        exit_code=0,
    )
