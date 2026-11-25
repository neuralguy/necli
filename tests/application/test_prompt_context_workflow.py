import subprocess
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import necli.bootstrap.prompts
from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.prompts import create_prompt_context_assembler, run_git_branch
from necli.core.models.agent import AgentMode
from necli.core.models.prompts import ExternalToolSummary, PromptContext, PromptTemplates
from necli.core.models.skills import SkillSummary


@pytest.fixture
def builder() -> PromptBuilder:
    return PromptBuilder(
        templates=PromptTemplates(
            role="ROLE SENTINEL",
            role_enforcement="ENFORCEMENT SENTINEL",
            base="BASE SENTINEL {externals}",
            mode_planning="PLANNING SENTINEL",
            subagents_swarm="SWARM SENTINEL",
            subagents_agent="SUBAGENTS SENTINEL",
        )
    )


def test_builder_subagent_excludes_non_subagent_content(builder: PromptBuilder) -> None:
    context = PromptContext(
        working_directory="/repo",
        date_text="2026-10-04",
        platform_text="SENTINEL PLATFORM",
        skills=(SkillSummary(name="s", description="d", path="p"),),
        mcp_tools=(ExternalToolSummary(full_name="mcp__srv__t", description="d", server_id="srv"),),
        proof="MAIN PROOF SENTINEL",
        project_instructions="MAIN PROJECT SENTINEL",
        user_role="MAIN USER ROLE SENTINEL",
        mode=AgentMode.SWARM,
        for_subagent=True,
    )
    actual = builder.build(context=context)

    assert "ROLE SENTINEL" not in actual
    assert "BASE SENTINEL" not in actual
    assert "ENFORCEMENT SENTINEL" not in actual
    assert "SUBAGENTS SENTINEL" not in actual
    assert "# Skills" not in actual
    assert "# MCP tools" not in actual
    assert "MAIN PROOF SENTINEL" not in actual
    assert "MAIN PROJECT SENTINEL" not in actual
    assert "MAIN USER ROLE SENTINEL" not in actual
    assert "SWARM SENTINEL" not in actual
    assert "/repo" in actual
    assert "SENTINEL PLATFORM" in actual


def test_builder_is_deterministic_for_same_context(builder: PromptBuilder) -> None:
    """Check identical contexts produce identical prompts"""
    context = PromptContext(
        mode=AgentMode.AGENT,
        working_directory="/repo",
        date_text="2026-10-04",
        platform_text="Linux 5.15 (x86_64)",
        git_branch="master",
        skills=(SkillSummary(name="runner", description="runs work", path="/p"),),
        mcp_tools=(
            ExternalToolSummary(
                full_name="mcp__srv__tool",
                description="does work",
                server_id="srv",
                server_status="connected",
                server_command="uvx",
                server_args=("pkg",),
            ),
        ),
    )

    assert builder.build(context=context) == builder.build(context=context)


def test_builder_renders_context_sentinels(builder: PromptBuilder) -> None:
    context = PromptContext(
        mode=AgentMode.AGENT,
        working_directory="/repo",
        date_text="2026-10-04",
        platform_text="Linux 5.15 (x86_64)",
        git_branch="master",
        project_instructions="Project rules here",
        skills=(SkillSummary(name="runner", description="runs work", path="/p"),),
        mcp_tools=(
            ExternalToolSummary(
                full_name="mcp__srv__tool",
                description="does work",
                server_id="srv",
                server_status="connected",
                server_command="uvx",
                server_args=("pkg",),
            ),
        ),
        proof="Working directory: /repo",
    )

    actual = builder.build(context=context)

    assert "ROLE SENTINEL" in actual
    assert "ENFORCEMENT SENTINEL" in actual
    assert "BASE SENTINEL" in actual
    assert "SUBAGENTS SENTINEL" in actual
    assert "Working directory: /repo" in actual
    assert "Git: branch=master" in actual
    assert "Model:" not in actual
    assert "provider:" not in actual
    assert "# AGENTS.md contents" in actual
    assert "Project rules here" in actual
    assert "runner: runs work" in actual
    assert "mcp__srv__tool — does work" in actual


def test_builder_planning_and_swarm_mode_blocks(builder: PromptBuilder) -> None:
    """Check planning and swarm mode blocks append in template order"""
    planning = builder.build(context=PromptContext(mode=AgentMode.PLANNING))
    swarm = builder.build(context=PromptContext(mode=AgentMode.SWARM))

    assert "PLANNING SENTINEL" in planning
    assert "SWARM SENTINEL" not in planning
    assert "SWARM SENTINEL" in swarm
    assert "PLANNING SENTINEL" not in swarm


@pytest.mark.parametrize("for_subagent", [False, True])
def test_builder_omits_model_identity(builder: PromptBuilder, for_subagent: bool) -> None:
    """Keep model and provider metadata out of main and worker prompts"""
    prompt = builder.build(context=PromptContext(for_subagent=for_subagent))

    assert "Model:" not in prompt
    assert "provider:" not in prompt


def test_builder_renders_skill_data(builder: PromptBuilder) -> None:
    """Check the skills block matches the template output"""
    prompt = builder.build(
        context=PromptContext(
            skills=(SkillSummary(name="runner", description="runs work", path="/p"),)
        )
    )

    assert "  - runner: runs work" in prompt
    assert "# Skills" in prompt


def test_builder_mcp_tools_block_renders_tool_data(builder: PromptBuilder) -> None:
    """Check the MCP tools block matches the template output"""
    prompt = builder.build(
        context=PromptContext(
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
        ),
    )

    assert "• srv [connected] — uvx pkg" in prompt
    assert "mcp__srv__tool — does work" in prompt


def test_builder_empty_context_renders_base_templates(builder: PromptBuilder) -> None:
    prompt = builder.build(context=PromptContext())

    assert "ROLE SENTINEL" in prompt
    assert "ENFORCEMENT SENTINEL" in prompt
    assert "BASE SENTINEL" in prompt
    assert "SUBAGENTS SENTINEL" in prompt


def test_assembler_uses_injected_dependencies() -> None:
    """Check assemble acquires every dependency through callables"""
    calls: list[str] = []

    def _skills() -> list[SkillSummary]:
        calls.append("skills")

        return [SkillSummary(name="s", description="d", path="p")]

    def _mcp() -> list[ExternalToolSummary]:
        calls.append("mcp")

        return []

    assembler = PromptContextAssembler(
        working_directory=lambda directory: directory or "/repo",
        git_branch=lambda cwd: calls.append("git") or "master",
        platform_text=lambda: calls.append("platform") or "Linux 5.15 (x86_64)",
        project_instructions=lambda directory: calls.append("instructions") or f"rules:{directory}",
        user_role=lambda: calls.append("role") or None,
        skills=_skills,
        mcp_tools=_mcp,
        clock=lambda: datetime(2026, 10, 4),
    )
    context = assembler.assemble(
        proof="proof",
        mode=AgentMode.PLANNING,
        working_dir="/repo",
        project_dir="/project",
    )

    assert context.mode is AgentMode.PLANNING
    assert context.working_directory == "/repo"
    assert context.date_text == "2026-10-04"
    assert context.platform_text == "Linux 5.15 (x86_64)"
    assert context.git_branch == "master"
    assert context.project_instructions == "rules:/project"
    assert context.skills[0].name == "s"
    assert context.user_role is None
    assert context.proof == "proof"
    assert context.for_subagent is False
    assert set(calls) == {"skills", "mcp", "git", "platform", "instructions", "role"}


def test_assembler_subagent_never_acquires_catalogs() -> None:
    """Check subagent assembly skips skills and MCP"""

    def _fail() -> list:
        raise AssertionError("subagent assembly must not acquire catalogs")

    assembler = PromptContextAssembler(
        working_directory=lambda directory: directory or "/repo",
        git_branch=lambda cwd: "",
        platform_text=lambda: "Linux 5.15 (x86_64)",
        project_instructions=lambda directory: _fail(),
        user_role=_fail,
        skills=_fail,
        mcp_tools=_fail,
        clock=lambda: datetime(2026, 10, 4),
    )
    context = assembler.assemble_subagent(working_dir="/repo")

    assert context.skills == ()
    assert context.mcp_tools == ()
    assert context.for_subagent is True
    assert context.project_instructions == ""
    assert context.user_role is None
    assert context.proof == ""


def test_assembler_normalizes_mode_once() -> None:
    """Check the typed mode passes through without re-normalization"""
    assembler = PromptContextAssembler(
        working_directory=lambda directory: directory or "/repo",
        git_branch=lambda cwd: "",
        platform_text=lambda: "p",
        project_instructions=lambda directory: "",
        user_role=lambda: None,
        skills=lambda: [],
        mcp_tools=lambda: [],
        clock=lambda: datetime(2026, 10, 4),
    )
    context = assembler.assemble(mode=AgentMode.SWARM)

    assert context.mode is AgentMode.SWARM


def test_composition_assembler_without_model_metadata(tmp_path: Path, monkeypatch) -> None:
    """Check real composition acquires environment without model metadata"""

    class FixedDatetime(datetime):
        """Return one fixed instant for the composed prompt date"""

        @classmethod
        def now(cls) -> datetime:
            """Return the fixed prompt date"""
            return datetime(2026, 10, 4)

    monkeypatch.setattr(necli.bootstrap.prompts, "datetime", FixedDatetime)
    working_directory = str(tmp_path)
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "AGENTS.md").write_text("integration rules", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("workspace rules", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    git_directories: list[str] = []
    run_git_branch = necli.bootstrap.prompts.run_git_branch

    def _record_git(working_dir: str) -> str:
        git_directories.append(working_dir)
        return run_git_branch(cwd=working_dir)

    monkeypatch.setattr(necli.bootstrap.prompts, "_git_branch", _record_git)
    assembler = create_prompt_context_assembler(
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
        user_prompts=SimpleNamespace(get_active_user_prompt=lambda: None),
        skills=SimpleNamespace(list=lambda: ()),
        integrations=SimpleNamespace(mcp_status=lambda: (), mcp_configs=lambda: ()),
        tool_catalog=SimpleNamespace(descriptors=lambda *, mode: ()),
    )
    context = assembler.assemble(project_dir=str(project_root))

    assert isinstance(context, PromptContext)
    assert context.mode is AgentMode.AGENT
    assert context.working_directory == working_directory
    assert context.date_text == "2026-10-04"
    assert context.project_instructions == "integration rules"
    assert git_directories == [working_directory]
    assert context.platform_text

    subagent = assembler.assemble_subagent(working_dir="")

    assert subagent.for_subagent is True
    assert subagent.working_directory == working_directory
    assert subagent.project_instructions == ""
    assert subagent.skills == ()
    assert subagent.mcp_tools == ()


def test_composition_assembler_run_git_branch(tmp_path: Path) -> None:
    """Check the real Git acquisition returns a branch or empty text"""
    project = tmp_path / "git-project"
    project.mkdir()
    subprocess.run(
        args=["git", "init", "-q"],
        cwd=project,
        capture_output=True,
        check=True,
    )

    assert run_git_branch(cwd=str(project)) == ""
    assert run_git_branch(cwd=str(tmp_path / "absent")) == ""
