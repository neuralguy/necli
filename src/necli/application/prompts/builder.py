from necli.core.models.agent import AgentMode
from necli.core.models.prompts import ExternalToolSummary, PromptContext, PromptTemplates


class PromptBuilder:
    """Build the complete system prompt from an explicit prompt context"""

    def __init__(self, *, templates: PromptTemplates) -> None:
        """Store immutable templates supplied by composition"""
        self.templates = templates

    def mode_switch_notice(self, *, mode: AgentMode) -> str:
        """Return the complete instructions for a newly activated mode"""
        instructions = self.templates.subagents_agent

        if mode == AgentMode.SWARM:
            instructions = self.templates.subagents_swarm
        elif mode == AgentMode.PLANNING:
            instructions = self.templates.mode_planning

        return f"[SYSTEM: Switched to {mode.value.upper()} mode]\n\n{instructions}"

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
        text += _build_mcp_tools_block(tools=context.mcp_tools)

        if context.memory:
            text += f"\n\n<persistent_memory>\n{context.memory}\n</persistent_memory>"

        return text


def _build_environment_block(context: PromptContext) -> str:
    """Build the runtime environment block"""
    lines = [
        "# Environment",
        f"- Working directory: {context.working_directory}",
        f"- Platform: {context.platform_text}",
        f"- Date: {context.date_text}",
        f"- Mode: {context.mode.value}",
    ]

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
        "If a task matches one of the skills below, load it FIRST via the `skill` tool — it returns detailed instructions to follow.",
        "Only load a skill when the task actually needs it.",
        "Available skills:",
    ]
    lines.extend(entries)
    lines.append("")

    return "\n".join(lines)


def _build_mcp_tools_block(*, tools: tuple[ExternalToolSummary, ...]) -> str:
    """Build the enabled MCP tools block"""
    if not tools:
        return ""

    by_server: dict[str, list[ExternalToolSummary]] = {}

    for tool in tools:
        by_server.setdefault(tool.server_id, []).append(tool)

    lines = [
        "\n# MCP tools",
        "In addition to built-in tools, MCP tools from external servers are available.",
        "Call them like any other tool, with name prefixed mcp__<server>__<tool>",
        "Pass arguments according to the tool's description.",
        "",
    ]

    for server_id, items in by_server.items():
        first = items[0]
        args_text = " ".join(first.server_args)
        lines.append(
            f"• {server_id} [{first.server_status}] — {first.server_command} {args_text}".rstrip()
        )

        for tool in items:
            desc = tool.description.strip().replace("\n", " ")

            if len(desc) > 200:
                desc = desc[:200] + "…"

            if desc:
                lines.append(f"    - {tool.full_name} — {desc}")
            else:
                lines.append(f"    - {tool.full_name}")

    lines.append("")

    return "\n".join(lines)
