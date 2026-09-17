"""Compose the final system prompt from role, mode, and runtime context blocks

Functions:
    _git_brief - Returns the current branch of the working directory
    _model_brief - Returns the active model and provider of the API session
    _build_environment_block - Builds the runtime environment block
    _build_skills_block - Builds the available skills block
    _build_mcp_tools_block - Builds the enabled MCP tools block
    _build_user_prompt_block - Loads the custom role prompt replacing the built-in role
    _build_project_instructions_block - Loads project instructions from the working directory
    _build_memory_block - Builds the persistent memory block
    build_system_prompt - Builds the complete system prompt for one model request
"""

import os
import platform
import subprocess
from datetime import datetime

import prompts.native
from config.logger import logger
from config.settings import memory_enabled
from prompts.user import get_active_user_prompt


def _build_environment_block(working_dir: str = "", mode: str = "agent") -> str:
    cwd = working_dir or os.getcwd()
    lines = [
        "# Environment",
        f"- Working directory: {cwd}",
        f"- Platform: {platform.system()} {platform.release()} ({platform.machine()})",
        f"- Date: {datetime.now().strftime('%Y-%m-%d')}",
        f"- Mode: {mode}",
    ]
    git_info = _git_brief(cwd)
    if git_info:
        lines.append(f"- Git: {git_info}")
    model_info = _model_brief()
    if model_info:
        lines.append(f"- Model: {model_info}")
    return "\n".join(lines)


def _git_brief(cwd: str) -> str:
    try:
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if head.returncode != 0:
            return ""
        branch = head.stdout.strip() or "(detached)"
        return f"branch={branch}"
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return ""


def _model_brief() -> str:
    try:
        from apis.agent_adapter import get_api_session
    except Exception:
        return ""
    try:
        sess = get_api_session()
        if not sess:
            return ""
        return f"{sess.model_id} (provider: {sess.provider_id})"
    except Exception:
        return ""


def _build_skills_block() -> str:
    try:
        from skills import discover_skills
    except Exception:
        return ""
    try:
        skills = discover_skills()
    except Exception:
        return ""
    if not skills:
        return ""
    entries = []
    for s in skills:
        desc = (s.description or "").strip()[:250] or "(no description)"
        entries.append(f"  - {s.name}: {desc}")
    if not entries:
        return ""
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


def _build_mcp_tools_block() -> str:
    try:
        from apis.mcp_client import list_mcp_servers, list_mcp_tools
    except Exception:
        return ""
    try:
        servers = list_mcp_servers()
        tools = list_mcp_tools()
    except Exception:
        return ""
    if not tools:
        return ""
    try:
        from tools.runtime.registry import is_tool_enabled

        tools = [tool for tool in tools if is_tool_enabled(tool.full_name)]
    except Exception:
        pass
    if not tools:
        return ""

    by_server: dict[str, list] = {}
    for t in tools:
        by_server.setdefault(t.server_id, []).append(t)

    call_line = "Call them like any other tool, with name prefixed mcp__<server>__<tool>"

    lines = [
        "\n# MCP tools",
        "In addition to built-in tools, MCP tools from external servers are available.",
        call_line,
        "Pass arguments according to the tool's description.",
        "",
    ]
    server_status = {s["id"]: s for s in servers}
    for sid, items in by_server.items():
        info = server_status.get(sid, {})
        status = info.get("status", "?")
        args_list = info.get("args", []) if isinstance(info.get("args"), list) else []
        lines.append(
            f"• {sid} [{status}] — {info.get('command', '')} {' '.join(args_list)}".rstrip()
        )
        for t in items:
            desc = (t.description or "").strip().replace("\n", " ")
            if len(desc) > 200:
                desc = desc[:200] + "…"
            lines.append(f"    - {t.full_name}{' — ' + desc if desc else ''}")
    lines.append("")
    return "\n".join(lines)


def _build_user_prompt_block() -> str:
    try:
        from config.settings import get as _settings_get

        if not bool(_settings_get("user_prompt_enabled", True)):
            return ""

        prompt = get_active_user_prompt()

        if prompt is None:
            return ""

        return prompt.text
    except Exception:
        logger.opt(exception=True).debug("user prompt block build failed")
        return ""


def _build_project_instructions_block(working_dir: str = "") -> str:
    """Load project instructions from the project directory"""
    path = os.path.join(working_dir or os.getcwd(), "AGENTS.md")

    if not os.path.isfile(path):
        return ""

    with open(path, encoding="utf-8") as project_instructions:
        return (
            "\n\n# AGENTS.md contents\n"
            "The following text is the complete contents of the workspace AGENTS.md file. "
            "It has already been loaded into this system prompt, so do not read AGENTS.md again "
            "unless you need to edit it or verify changes made after this prompt was built:\n"
            f"{project_instructions.read().strip()}"
        )


def _build_memory_block(working_dir: str = "", memory_query: str = "") -> str:
    if not memory_enabled():
        return ""
    try:
        from memory import format_memory_block

        entries = (
            format_memory_block(working_dir or None, query=memory_query)
            if memory_query
            else format_memory_block(working_dir or None)
        )
        if not entries:
            return ""
        return "\n\n<persistent_memory>\n" + entries + "\n</persistent_memory>"
    except Exception:
        logger.opt(exception=True).debug("memory block build failed")
        return ""


def build_system_prompt(
    proof: str = "",
    mode: str = "agent",
    working_dir: str = "",
    for_subagent: bool = False,
    memory_query: str = "",
    project_dir: str = "",
) -> str:
    mod = prompts.native

    # The user role is the first prompt block; the built-in role is only a fallback.
    role = _build_user_prompt_block() or mod.ROLE.strip()
    parts = [role, mod.ROLE_ENFORCEMENT.strip(), mod.BASE]

    # Conditional sections
    if mode == "planning":
        parts.append(mod.MODE_PLANNING)
    elif mode == "swarm":
        parts.append(mod.MODE_SWARM)

    if not for_subagent:
        parts.append(mod.NOT_SUBAGENT)

    text = "\n\n".join(parts)

    # Replace externals
    env_block = _build_environment_block(working_dir=working_dir, mode=mode)
    externals_parts = [proof, "", env_block] if proof else [env_block]
    text = text.replace("{externals}", "\n\n".join(externals_parts))

    # Append dynamic blocks. Subagents get a minimal prompt: project
    # instructions from the project root, but no skills catalog, MCP listing,
    # or persistent memory — their brief already contains what they need.
    text += _build_project_instructions_block(
        working_dir=project_dir or working_dir
    )
    if for_subagent:
        return text
    text += _build_skills_block()
    text += _build_mcp_tools_block()
    if memory_enabled():
        text += _build_memory_block(working_dir, memory_query)

    logger.debug(
        f"build_system_prompt: {len(text)} chars (proof={len(proof)}, mode={mode})"
    )
    return text
