import pytest

from necli.bootstrap.prompts import build_subagent_system_extension
from necli.resources.prompts import base, subagents


@pytest.mark.parametrize("role", ["implement", "verify"])
def test_acceptance_criteria_reach_worker_system_prompt(role):
    """Pass the same observable requirements to both implementation and verification"""
    prompt = build_subagent_system_extension(working_dir="/work", branch=None, preset_name="", preset_body="", dependency_context="", wave_size=1, foreground_timeout_seconds=123, role=role, goal_items=(("1.1", "Observable behavior works"),))
    assert "[1.1] Observable behavior works" in prompt


def test_subagent_timeout_is_supplied_by_caller():
    """Render execution timeout without importing a concrete shell implementation"""
    prompt = build_subagent_system_extension(
        working_dir="/work",
        branch=None,
        preset_name="",
        preset_body="",
        dependency_context="",
        wave_size=1,
        foreground_timeout_seconds=123,
    )
    assert "Shell commands time out at 123s" in prompt


@pytest.mark.parametrize("role", ["scout", "implement", "verify", "merge"])
def test_only_implement_receives_copied_work_rules(role: str) -> None:
    """Include independent copies of the selected main rules only for implement"""
    prompt = build_subagent_system_extension(
        working_dir="/work", branch=None, preset_name="", preset_body="",
        dependency_context="", wave_size=1, foreground_timeout_seconds=123, role=role,
    )

    for name in ("TOOL_CALL_FORMAT", "OUTCOME_DISCIPLINE", "VERIFICATION"):
        block = getattr(subagents, name)
        if role == "implement":
            assert block in prompt
        else:
            assert block not in prompt

    assert base.ROLE not in prompt
    assert base.RULES not in prompt
    assert "finish" not in prompt


def test_worker_prompt_includes_supplied_context() -> None:
    """Include caller-provided branch, preset, dependencies, and brief"""
    prompt = build_subagent_system_extension(
        working_dir="/work", branch="worker", preset_name="custom", preset_body="PRESET BODY",
        dependency_context="DEPENDENCY BODY", wave_size=2,
        foreground_timeout_seconds=123, brief="BRIEF BODY",
    )
    assert "isolated worktree: worker" in prompt
    assert "PRESET BODY" in prompt
    assert "DEPENDENCY BODY" in prompt
    assert "BRIEF BODY" in prompt
    assert subagents.SINGLE_WORKER not in prompt
