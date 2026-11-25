import os
import platform
import subprocess
from datetime import datetime
from functools import partial
from importlib.resources import files

from necli.application.integrations.service import IntegrationService
from necli.application.memory.service import format_memory_block
from necli.application.prompts.assembler import PromptContextAssembler
from necli.core.models.agent import AgentMode
from necli.core.models.prompts import ExternalToolSummary
from necli.core.models.skills import SkillSummary
from necli.core.ports.memory import MemoryRepository
from necli.core.ports.settings import SettingsPort
from necli.core.ports.skills import SkillRepository
from necli.core.ports.tools import ToolCatalog
from necli.core.ports.user_prompts import UserPromptRepository
from necli.resources.prompts import subagents
from necli.resources.prompts.base import ROLE


def build_subagent_system_extension(
    working_dir: str,
    branch: str | None,
    preset_name: str,
    preset_body: str,
    dependency_context: str,
    wave_size: int,
    foreground_timeout_seconds: float,
    role: str = "implement",
    brief: str = "",
    goal_items: tuple[tuple[str, str], ...] = (),
    code: bool = False,
) -> str:
    """Assemble worker instructions independently of the main agent templates"""
    prompt = subagents.WORKER

    if branch:
        prompt += f"Working directory: {working_dir} (isolated worktree: {branch}). "
        prompt += subagents.ISOLATED_WORKSPACE
    else:
        prompt += f"Working directory: {working_dir}\n"
        prompt += subagents.SHARED_WORKSPACE

    if role not in {"merge", "verify"}:
        prompt += subagents.GIT_RESTRICTION

    prompt += subagents.TOOLS
    prompt += f"{subagents.SHELL_TIMEOUT}{foreground_timeout_seconds:g}s.\n"

    if role == "scout" and code:
        prompt += subagents.SCOUT_CODE
    else:
        prompt += "\n" + files(package="necli.resources.bundle").joinpath("agents", role, "AGENT.md").read_text(encoding="utf-8")

    if role == "implement":
        prompt += "\n\n".join([
            subagents.TOOL_CALL_FORMAT,
            subagents.OUTCOME_DISCIPLINE,
            subagents.VERIFICATION,
        ])

    if preset_body:
        prompt += f"{subagents.PRESET}{preset_name} ━━━\n{preset_body}\n"

    if goal_items:
        prompt += "\nACCEPTANCE CRITERIA\n"

        if role == "verify":
            prompt += "Check each requirement and report exactly these IDs in GOAL:\n"

        prompt += "".join(f"[{key}] {criterion}\n" for key, criterion in goal_items)

    if brief:
        prompt += f"{subagents.BRIEF}{brief}\n"

    if dependency_context:
        prompt += f"{subagents.DEPENDENCIES}{dependency_context}\n"

    prompt += subagents.COMPLETION

    if wave_size <= 1:
        prompt += subagents.SINGLE_WORKER

    return prompt


def run_git_branch(cwd: str) -> str:
    """Return the current Git branch of a directory"""
    try:
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return ""

    if head.returncode != 0:
        return ""

    return head.stdout.strip() or "(detached)"


def _working_directory(working_dir: str) -> str:
    """Resolve an empty requested directory to the process working directory"""
    return working_dir or os.getcwd()


def _platform_text() -> str:
    """Return the runtime platform description"""
    return f"{platform.system()} {platform.release()} ({platform.machine()})"


def _git_branch(working_dir: str) -> str:
    """Return the Git branch of the effective working directory"""
    return run_git_branch(cwd=working_dir)


def _project_instructions(working_dir: str) -> str:
    """Read the raw project instructions from a directory"""
    path = os.path.join(working_dir, "AGENTS.md")

    if not os.path.isfile(path):
        return ""

    with open(path, encoding="utf-8") as instructions_file:
        return instructions_file.read().strip()


def _user_role(*, settings: SettingsPort, user_prompts: UserPromptRepository) -> str:
    """Read current role enablement and return the selected prompt or built-in fallback"""

    if not settings.get(key="user_prompt_enabled", default=True):
        return ROLE.strip()

    prompt = user_prompts.get_active_user_prompt()

    if prompt is None:
        return ROLE.strip()

    return prompt.text


def _skills(*, repository: SkillRepository) -> list[SkillSummary]:
    """List available skill summaries"""
    return list(repository.list())


def _memory_block(working_dir: str, memory_query: str, *, repository: MemoryRepository, enabled: bool) -> str:
    """Build the persistent memory block text when memory is enabled"""
    if not enabled:
        return ""

    return format_memory_block(
        global_memories=repository.scan(working_dir=working_dir, scope="global"),
        project_memories=repository.scan(working_dir=working_dir, scope="project"),
        query=memory_query,
    )


def _mcp_tools(*, integrations: IntegrationService, tool_catalog: ToolCatalog) -> list[ExternalToolSummary]:
    """List enabled external MCP tool summaries from the supplied owners"""
    server_info = {server["id"]: server for server in integrations.mcp_status()}
    server_configs = {server["id"]: server for server in integrations.mcp_configs()}
    summaries = []

    for descriptor in tool_catalog.descriptors(mode=AgentMode.AGENT):
        if not descriptor.name.startswith("mcp__"):
            continue

        _, server_id, _ = descriptor.name.split("__", 2)
        info = server_info.get(server_id, {})
        config = server_configs.get(server_id, {})
        summaries.append(
            ExternalToolSummary(
                full_name=descriptor.name,
                description=descriptor.description,
                server_id=server_id,
                server_status=info.get("status", "?"),
                server_command=config.get("command", ""),
                server_args=tuple(config.get("args", [])),
            )
        )

    return summaries


def create_prompt_context_assembler(
    *,
    settings: SettingsPort,
    user_prompts: UserPromptRepository,
    skills: SkillRepository,
    memory: MemoryRepository,
    integrations: IntegrationService,
    tool_catalog: ToolCatalog,
) -> PromptContextAssembler:
    """Build the assembler with explicit acquisition dependencies"""

    memory_is_enabled = bool(settings.get(key="memory_enabled", default=True))

    return PromptContextAssembler(
        working_directory=_working_directory,
        git_branch=_git_branch,
        platform_text=_platform_text,
        project_instructions=_project_instructions,
        user_role=partial(_user_role, settings=settings, user_prompts=user_prompts),
        skills=partial(_skills, repository=skills),
        memory_block=partial(_memory_block, repository=memory, enabled=memory_is_enabled),
        mcp_tools=partial(_mcp_tools, integrations=integrations, tool_catalog=tool_catalog),
        clock=datetime.now,
    )
