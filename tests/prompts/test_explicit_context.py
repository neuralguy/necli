from datetime import datetime

from necli.application.prompts.assembler import PromptContextAssembler
from necli.application.prompts.builder import PromptBuilder
from necli.core.models.prompts import PromptContext, PromptTemplates


def test_builder_includes_explicit_context_deterministically():
    """Produce identical prompts for the same complete input context"""
    context = PromptContext(
        working_directory="/workspace",
        date_text="2026-10-07",
        platform_text="test",
        user_role="explicit role",
    )
    builder = PromptBuilder(
        templates=PromptTemplates(
            role="role",
            role_enforcement="enforcement",
            base="{externals}",
            mode_planning="planning",
            subagents_swarm="swarm",
            subagents_agent="subagents",
        )
    )
    first = builder.build(context=context)
    assert builder.build(context=context) == first
    assert "/workspace" in first
    assert "explicit role" in first


def test_assembler_uses_injected_environment():
    """Acquire environment without concrete workspace or configuration services"""
    assembler = PromptContextAssembler(
        working_directory=lambda path: path,
        git_branch=lambda path: "branch",
        platform_text=lambda: "platform",
        project_instructions=lambda path: f"instructions {path}",
        user_role=lambda: "role",
        skills=lambda: [],
        mcp_tools=lambda: [],
        clock=lambda: datetime(year=2026, month=10, day=7),
    )
    context = assembler.assemble(working_dir="/work")
    assert context.working_directory == "/work"
    assert context.date_text == "2026-10-07"
    assert context.git_branch == "branch"
    assert context.project_instructions == "instructions /work"
