import pytest

from necli.bootstrap.prompts import build_subagent_system_extension
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.prompts import PromptContext
from necli.resources.prompts import base, subagents


@pytest.mark.parametrize("role", ["implement", "verify"])
def test_acceptance_criteria_reach_worker_system_prompt(role):
    """Pass the same observable requirements to both implementation and verification"""
    prompt = "\n\n".join(build_subagent_system_extension(preset_name="", preset_body="", dependency_context="", foreground_timeout_seconds=123, role=role, goal_items=(("1.1", "Observable behavior works"),)))
    assert "[1.1] Observable behavior works" in prompt


def test_subagent_timeout_is_supplied_by_caller():
    """Render execution timeout without importing a concrete shell implementation"""
    prompt = "\n\n".join(build_subagent_system_extension(
        preset_name="", preset_body="", dependency_context="", foreground_timeout_seconds=123,
    ))
    assert "Shell commands time out at 123s" in prompt


@pytest.mark.parametrize("role", ["scout", "implement", "verify", "merge"])
def test_every_role_receives_batching_and_only_implement_receives_other_work_rules(role: str) -> None:
    """Give batching to all roles but modification and verification policy only to implement"""
    prompt = "\n\n".join(build_subagent_system_extension(
        preset_name="", preset_body="", dependency_context="", foreground_timeout_seconds=123, role=role,
    ))

    assert subagents.TOOL_CALL_FORMAT in prompt
    for name in ("OUTCOME_DISCIPLINE", "VERIFICATION"):
        block = getattr(subagents, name).strip()
        assert (block in prompt) == (role == "implement")

    assert base.ROLE not in prompt
    assert base.RULES not in prompt


def test_worker_prompt_includes_supplied_context() -> None:
    """Include caller-provided preset, dependencies, and brief"""
    prompt = "\n\n".join(build_subagent_system_extension(
        preset_name="custom", preset_body="PRESET BODY", dependency_context="DEPENDENCY BODY",
        foreground_timeout_seconds=123, brief="BRIEF BODY",
    ))
    assert "isolated worktree" not in prompt
    assert "The orchestrator owns workspace allocation" not in prompt
    assert "PRESET BODY" in prompt
    assert "DEPENDENCY BODY" in prompt
    assert "BRIEF BODY" in prompt
    assert "There are no concurrent peers in this wave." not in prompt


def test_subagent_environment_excludes_date_mode_and_git_branch() -> None:
    context = PromptContext(working_directory="/work", platform_text="Linux", date_text="2026-11-04", git_branch="topic", for_subagent=True)
    prompt = PromptBuilder(templates=None).build(context=context)
    assert prompt == "# Environment\n- Platform: Linux\n- Working directory: /work"


def test_parent_instructions_delegate_answer_format_to_role() -> None:
    assert "Never prescribe the format" in base.SUBAGENTS_AGENT
    assert "Never prescribe the format" in base.SUBAGENTS_SWARM


def test_removed_worker_prompt_fragments() -> None:
    prompt = "\n\n".join(build_subagent_system_extension(preset_name="", preset_body="", dependency_context="", foreground_timeout_seconds=60, role="implement"))

    for forbidden in (
        "The orchestrator owns workspace allocation and integration validation",
        "Write only to your assigned independent files",
        "Use native function calls for tools, never textual XML markup",
        "There are no concurrent peers in this wave",
        "Use scout findings",
        "Use scout's findings",
        "Inspect more only for a concrete blocker",
    ):
        assert forbidden not in prompt
