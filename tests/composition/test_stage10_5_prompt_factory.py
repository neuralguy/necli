from datetime import datetime
from pathlib import Path

import pytest

from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.prompts import create_prompt_context_assembler
from necli.core.models.agent import AgentMode
from necli.core.models.prompts import PromptTemplates, UserPrompt
from necli.core.models.skills import SkillSummary
from necli.core.models.tools import ToolDescriptor, ToolPolicy
from necli.infrastructure.persistence.user_prompts import FileUserPromptRepository
from necli.resources.prompts.base import ROLE


class Settings:
    """Provide configured prompt feature states"""

    def __init__(self, *, enabled: bool = True) -> None:
        """Store mutable prompt settings"""
        self.data = {"user_prompt_enabled": enabled}

    def set_value(self, *, key: str, value: object) -> None:
        """Update one setting"""
        self.data[key] = value

    def get(self, *, key: str, default: object = None) -> object:
        """Return enabled prompt features"""
        return self.data.get(key, True)


class UserPrompts:
    """Provide a selected role prompt"""

    def get_active_user_prompt(self) -> UserPrompt:
        """Return the selected role prompt"""
        return UserPrompt(name="custom", path=Path("custom.md"), text="Custom role")


class Skills:
    """Provide prompt skill summaries"""

    def list(self) -> list[SkillSummary]:
        """Return fixed skill summaries"""
        return [SkillSummary(name="skill", description="description", path="skill.md")]


class Integrations:
    """Provide connected integration metadata"""

    def mcp_status(self) -> list[dict[str, str]]:
        """Return fixed connected server metadata"""
        return [{"id": "demo", "status": "connected"}]

    def mcp_configs(self) -> list[dict[str, object]]:
        """Return fixed server configuration"""
        return [{"id": "demo", "command": "server", "args": ["--fixed"]}]


class Catalog:
    """Provide enabled tool descriptors"""

    def descriptors(self, *, mode: AgentMode) -> tuple[ToolDescriptor, ...]:
        """Return enabled MCP tool descriptors"""
        return (
            ToolDescriptor(
                name="mcp__demo__lookup",
                description="Look up data",
                input_schema={},
                policy=ToolPolicy(
                    allowed_modes=frozenset({mode}), scheduling="serial", stream_phase="inline"
                ),
                category="mcp",
            ),
        )


def test_prompt_factory_assembles_explicit_acquisition_data(tmp_path: Path) -> None:
    """Verify prompt inputs come from supplied collaborators"""
    (tmp_path / "AGENTS.md").write_text("Project instructions", encoding="utf-8")
    assembler = create_prompt_context_assembler(
        settings=Settings(),
        user_prompts=UserPrompts(),
        skills=Skills(),
        integrations=Integrations(),
        tool_catalog=Catalog(),
    )
    assembler._clock = lambda: datetime(2026, 10, 8)

    context = assembler.assemble(working_dir=str(tmp_path))

    assert context.project_instructions == "Project instructions"
    assert context.user_role == "Custom role"
    assert [skill.name for skill in context.skills] == ["skill"]
    assert [
        (tool.full_name, tool.server_status, tool.server_command, tool.server_args)
        for tool in context.mcp_tools
    ] == [("mcp__demo__lookup", "connected", "server", ("--fixed",))]


@pytest.mark.parametrize("enabled", [False, True])
def test_prompt_factory_reads_live_role_changes(tmp_path: Path, enabled: bool) -> None:
    """Apply role toggles, selection, and edits to the next prompt without rebuilding"""
    settings = Settings(enabled=enabled)
    settings.set_value(key="active_user_prompt", value="")
    directory = tmp_path / "prompts"
    directory.mkdir()
    repository = FileUserPromptRepository(
        directory=directory, legacy_path=tmp_path / "legacy.md", settings=settings
    )
    repository.create_user_prompt(name="first", text="First custom role")
    assembler = create_prompt_context_assembler(
        settings=settings,
        user_prompts=repository,
        skills=Skills(),
        integrations=Integrations(),
        tool_catalog=Catalog(),
    )
    builder = PromptBuilder(
        templates=PromptTemplates(
            role=ROLE, role_enforcement="", base="", mode_planning="",
            subagents_swarm="", subagents_agent="",
        )
    )

    for current_enabled in (enabled, not enabled, enabled):
        settings.set_value(key="user_prompt_enabled", value=current_enabled)
        prompt = builder.build(context=assembler.assemble(working_dir=str(tmp_path)))

        if current_enabled:
            assert prompt.startswith("First custom role\n\n")
        else:
            assert prompt.startswith(f"{ROLE.strip()}\n\n")

    settings.set_value(key="user_prompt_enabled", value=True)
    repository.create_user_prompt(name="second", text="Second custom role")
    assert builder.build(context=assembler.assemble(working_dir=str(tmp_path))).startswith(
        "Second custom role\n\n"
    )
    repository.select_user_prompt(name="first")
    repository.update_user_prompt(name="first", text="Updated custom role")
    assert builder.build(context=assembler.assemble(working_dir=str(tmp_path))).startswith(
        "Updated custom role\n\n"
    )
    repository.delete_user_prompt(name="first")
    assert builder.build(context=assembler.assemble(working_dir=str(tmp_path))).startswith(
        f"{ROLE.strip()}\n\n"
    )
