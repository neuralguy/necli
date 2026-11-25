from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from necli.core.models.mode import AgentMode
from necli.core.models.prompts import ExternalToolSummary, PromptContext, PromptTemplates
from necli.core.models.skills import SkillInfo, SkillSummary
from necli.core.models.workspace import (
    WorkspaceOutcome,
    WorkspaceSetupError,
)


def _prompt_builder():
    """Supply explicit immutable resource text; builders never load resource globals."""
    from necli.application.prompts.builder import PromptBuilder

    return PromptBuilder(
        templates=PromptTemplates(
            role="Agent",
            role_enforcement="Use tools responsibly",
            base="{externals}",
            mode_planning="Planning",
            subagents_swarm="Swarm",
            subagents_agent="Subagent guidance",
        )
    )


def test_skill_info_canonical_model() -> None:
    """Check SkillInfo fields and immutability"""
    skill = SkillInfo(name="n", description="d", path=Path("/s"), body="b")

    assert skill.name == "n"
    assert skill.body == "b"

    with pytest.raises(FrozenInstanceError):
        skill.name = "other"


def test_prompt_context_is_frozen_without_model_metadata() -> None:
    """Check PromptContext fields and immutability"""
    context = PromptContext(
        mode=AgentMode.AGENT,
        working_directory="/repo",
        date_text="2026-10-04",
        platform_text="Linux 5.15 (x86_64)",
        git_branch="master",
        project_instructions="instructions",
        skills=(SkillSummary(name="s", description="d", path="p"),),
        mcp_tools=(),
        user_role="role",
        proof="proof",
        for_subagent=False,
    )

    assert context.mode is AgentMode.AGENT
    assert context.skills[0].name == "s"

    with pytest.raises(FrozenInstanceError):
        context.working_directory = "/other"


def test_workspace_outcome_immutable_metadata() -> None:
    """Check WorkspaceOutcome immutability and defaults"""
    outcome = WorkspaceOutcome(
        commit_sha="abc", commits_count=1, files_changed=("a",), diff_stat="s", has_changes=True
    )

    assert outcome.commit_sha == "abc"
    assert outcome.has_changes is True

    with pytest.raises(FrozenInstanceError):
        outcome.commit_sha = "other"


def test_workspace_setup_error_carries_user_message() -> None:
    """Check the neutral setup error message"""
    error = WorkspaceSetupError("Git setup failed: no git")

    assert "Git setup failed" in str(error)

    with pytest.raises(WorkspaceSetupError):
        raise WorkspaceSetupError("Worktree setup failed: boom")


def test_prompt_builder_deterministic_for_same_context() -> None:
    """Check builder determinism without model metadata"""

    builder = _prompt_builder()

    context = PromptContext(
        mode=AgentMode.AGENT,
        working_directory="/repo",
        date_text="2026-10-04",
        platform_text="Linux 5.15 (x86_64)",
        git_branch="master",
    )
    first = builder.build(context=context)
    second = builder.build(context=context)

    assert first == second
    assert "Model:" not in first
    assert "provider:" not in first
    assert "Git: branch=master" in first
    assert "Working directory: /repo" in first
    assert "Date: 2026-10-04" in first


def test_prompt_builder_uses_mcp_server_metadata() -> None:
    """Check the MCP block output format"""

    context = PromptContext(
        mcp_tools=(
            ExternalToolSummary(
                full_name="mcp__srv__tool",
                description="does\nwork",
                server_id="srv",
                server_status="connected",
                server_command="uvx",
                server_args=("pkg",),
            ),
        ),
    )
    prompt = _prompt_builder().build(context=context)

    assert "• srv [connected] — uvx pkg" in prompt
    assert "mcp__srv__tool — does work" in prompt


def test_prompt_builder_subagent_omits_catalogs() -> None:
    """Check subagent prompt minimality"""

    context = PromptContext(
        working_directory="/repo",
        project_instructions="instructions",
        skills=(SkillSummary(name="s", description="d", path="p"),),
        for_subagent=True,
    )
    prompt = _prompt_builder().build(context=context)

    assert "instructions" not in prompt
    assert "# Skills" not in prompt
    assert "# MCP tools" not in prompt
    assert "### [user]" not in prompt


def test_prompt_builder_skills_block() -> None:
    """Check the skills block output"""

    context = PromptContext(
        skills=(SkillSummary(name="runner", description="runs work", path="/p"),),
    )
    prompt = _prompt_builder().build(context=context)

    assert "- runner: runs work" in prompt


def test_filesystem_skill_repository_crud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check real skill discovery and user CRUD"""
    from necli.infrastructure.configuration import paths as config_paths
    from necli.infrastructure.skills.filesystem import FilesystemSkillRepository

    user_dir = tmp_path / "skills" / "user"
    bundled_dir = tmp_path / "skills" / "default"
    bundled_dir.mkdir(parents=True)
    (bundled_dir / "bundled-skill").mkdir()
    (bundled_dir / "bundled-skill" / "SKILL.md").write_text(
        "---\nname: bundled-skill\ndescription: bundled\n---\n\nBundled body\n", encoding="utf-8"
    )
    monkeypatch.setattr(config_paths, "USER_SKILLS_DIR", user_dir)

    repository = FilesystemSkillRepository()
    repository.bundled_dir = bundled_dir

    discovered = repository.list()
    assert [skill.name for skill in discovered] == ["bundled-skill"]

    loaded = repository.load(name="bundled-skill")
    assert loaded is not None
    assert loaded.body == "Bundled body"

    created = repository.create(name="user-skill", description="probe skill", body="probe body")
    assert repository.is_user(skill=created) is True
    assert repository.read(name="user-skill") == "probe body"

    reloaded = FilesystemSkillRepository()
    reloaded.bundled_dir = bundled_dir
    assert reloaded.load(name="user-skill") is not None

    assert repository.remove(name="user-skill") is True
    assert repository.remove(name="user-skill") is False
    assert repository.remove(name="bundled-skill") is False


def test_filesystem_preset_repository_crud(tmp_path: Path) -> None:
    """Check real preset create, load, and remove"""
    from necli.infrastructure.presets.filesystem import FilesystemAgentPresetRepository

    directory = tmp_path / "agents"
    repository = FilesystemAgentPresetRepository(directory=directory)

    assert repository.directory == directory
    system_presets = repository.list()
    assert {preset.name for preset in system_presets} == {"scout", "implement", "verify", "merge"}
    assert all(preset.system for preset in system_presets)

    created = repository.create(
        name="probe", description="preset probe", body="body text", model="m1"
    )

    assert created.model == "m1"
    assert created.path == directory / "probe"

    loaded = repository.load(name="probe")
    assert loaded is not None
    assert loaded.body == "body text"
    assert {preset.name for preset in repository.list()} == {
        "scout",
        "implement",
        "verify",
        "merge",
        "probe",
    }

    by_directory_name = repository.load(name="probe")
    assert by_directory_name is not None

    assert repository.remove(name="probe") is True
    assert repository.remove(name="probe") is False
    assert {preset.name for preset in repository.list()} == {
        "scout",
        "implement",
        "verify",
        "merge",
    }


