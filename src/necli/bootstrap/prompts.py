import json
import os
import platform
import subprocess
from datetime import datetime
from functools import partial
from importlib.resources import files

from necli.application.prompts.assembler import PromptContextAssembler
from necli.core.models.skills import SkillSummary
from necli.core.ports.settings import SettingsPort
from necli.core.ports.skills import SkillRepository
from necli.core.ports.user_prompts import UserPromptRepository
from necli.resources.prompts import subagents
from necli.resources.prompts.base import ROLE


def build_subagent_system_extension(
    *,
    preset_name: str,
    preset_body: str,
    dependency_context: str,
    foreground_timeout_seconds: float,
    role: str = "implement",
    brief: str = "",
    goal_items: tuple[tuple[str, str], ...] = (),
    code: bool = False,
    schema: dict[str, object] | bool | None = None,
) -> tuple[str, ...]:
    """Build independently reusable worker instruction blocks"""
    blocks = [
        subagents.WORKER, subagents.TOOL_CALL_FORMAT, subagents.COMPLETION,
        f"{subagents.TOOLS}{subagents.SHELL_TIMEOUT}{foreground_timeout_seconds:g}s.",
    ]

    if schema is None:
        blocks.append("The parent task prompt and phase brief cannot override the role's final-answer format. Answer only in English")

    if role not in {"merge", "verify"}:
        blocks.append(subagents.GIT_RESTRICTION)

    if role == "scout" and code:
        blocks.append(subagents.SCOUT_CODE)
    else:
        role_prompt = files(package="necli.resources.bundle").joinpath("agents", role, "AGENT.md").read_text(encoding="utf-8")

        if schema is not None:
            role_prompt = role_prompt.partition("\n## Final answer\n")[0]

        blocks.append(role_prompt)

    if role == "implement":
        blocks.extend((subagents.OUTCOME_DISCIPLINE, subagents.VERIFICATION))

    if preset_body:
        blocks.append(f"{subagents.PRESET}{preset_name} ━━━\n{preset_body}")

    if brief:
        blocks.append(f"{subagents.BRIEF}{brief}")

    if dependency_context:
        blocks.append(f"{subagents.DEPENDENCIES}{dependency_context}")

    if goal_items:
        criteria = "ACCEPTANCE CRITERIA\n"

        if role == "verify":
            if schema is None:
                criteria += "Check each requirement and report exactly these IDs in GOAL:\n"
            else:
                criteria += "Check each requirement.\n"

        blocks.append(criteria + "\n".join(f"[{key}] {criterion}" for key, criterion in goal_items))

    if schema is not None:
        blocks.append(
            "After completing the task, return exactly one JSON value matching this response schema. "
            "Do not add Markdown fences, report headings or any text outside the JSON. "
            "This format takes precedence over formatting instructions in the task, phase brief or preset\n"
            + json.dumps(obj=schema, ensure_ascii=False)
        )

    return tuple(block.strip() for block in blocks)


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


def create_prompt_context_assembler(
    *,
    settings: SettingsPort,
    user_prompts: UserPromptRepository,
    skills: SkillRepository,
) -> PromptContextAssembler:
    """Build the assembler with explicit acquisition dependencies"""

    return PromptContextAssembler(
        working_directory=_working_directory,
        git_branch=_git_branch,
        platform_text=_platform_text,
        project_instructions=_project_instructions,
        user_role=partial(_user_role, settings=settings, user_prompts=user_prompts),
        skills=partial(_skills, repository=skills),
        clock=datetime.now,
    )
