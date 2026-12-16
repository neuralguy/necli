from necli.core.models.agent import AgentMode
from necli.core.models.prompts import PromptContext, PromptTemplates


class PromptBuilder:
    """Build the complete system prompt from an explicit prompt context"""

    def __init__(self, *, templates: PromptTemplates) -> None:
        """Store immutable templates supplied by composition"""
        self.templates = templates

    def build(self, *, context: PromptContext) -> str:
        """Build the complete system prompt for one context"""
        if context.for_subagent:
            return _build_environment_block(context=context)

        if context.user_role:
            role = context.user_role
        else:
            role = self.templates.role.strip()

        parts = [role, self.templates.role_enforcement.strip(), self.templates.base]

        if context.mode == AgentMode.PLANNING:
            parts.append(self.templates.mode_planning)
        elif context.mode == AgentMode.SWARM:
            parts.append(self.templates.subagents_swarm)
        else:
            parts.append(self.templates.subagents_agent)

        text = "\n\n".join(parts)
        environment_block = _build_environment_block(context=context)

        if context.proof:
            externals_text = "\n\n".join([context.proof, "", environment_block])
        else:
            externals_text = environment_block

        text = text.replace("{externals}", externals_text)
        text += _build_project_instructions_block(instructions=context.project_instructions)

        text += _build_skills_block(skills=context.skills)

        return text


def _build_environment_block(context: PromptContext) -> str:
    """Build the runtime environment block"""
    if context.for_subagent:
        return f"# Environment\n- Platform: {context.platform_text}\n- Working directory: {context.working_directory}"

    lines = [
        "# Environment",
        f"- Working directory: {context.working_directory}",
        f"- Platform: {context.platform_text}",
    ]

    lines.extend((f"- Date: {context.date_text}", f"- Mode: {context.mode.value}"))

    if context.git_branch:
        lines.append(f"- Git: branch={context.git_branch}")

    return "\n".join(lines)


def _build_project_instructions_block(*, instructions: str) -> str:
    """Build the AGENTS.md instructions block"""
    if not instructions:
        return ""

    return (
        "\n\n# AGENTS.md contents\n"
        "The following text is the complete contents of the workspace AGENTS.md file. "
        "It has already been loaded into this system prompt, so do not read AGENTS.md again "
        "unless you need to edit it or verify changes made after this prompt was built:\n"
        f"{instructions.strip()}"
    )


def _build_skills_block(*, skills: tuple) -> str:
    """Build the available skills block"""
    if not skills:
        return ""

    entries = []

    for skill in skills:
        desc = skill.description.strip()[:250] or "(no description)"
        entries.append(f"  - {skill.name}: {desc}")

    lines = [
        "\n# Skills",
        "Skills are specialized instruction sets that extend your abilities.",
        "Before starting work that needs a skill, use its instructions if they are already in the current conversation context",
        "Call `skill` only if the task needs the skill and its instructions are missing from the current context. A new user message is not a reason to reload it",
        "Resolve relative resource paths from the skill directory shown with the instructions, not from the working directory. Load only the files needed for the task",
        "Available skills:",
    ]
    lines.extend(entries)
    lines.append("")

    return "\n".join(lines)
