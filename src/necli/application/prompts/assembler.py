from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.prompts import ExternalToolSummary, PromptContext
from necli.core.models.skills import SkillSummary


class PromptContextAssembler:
    """Collect environment, instructions, skills, memory, and MCP inputs"""

    def __init__(
        self,
        *,
        model: ModelSelection | None,
        working_directory: Callable[[str], str],
        git_branch: Callable[[str], str],
        platform_text: Callable[[], str],
        project_instructions: Callable[[str], str],
        user_role: Callable[[], str | None],
        skills: Callable[[], list[SkillSummary]],
        memory_block: Callable[[str, str], str],
        mcp_tools: Callable[[], list[ExternalToolSummary]],
        clock: Callable[[], datetime],
    ) -> None:
        """Store the bound model and the acquisition dependencies"""
        self._model = model
        self._working_directory = working_directory
        self._git_branch = git_branch
        self._platform_text = platform_text
        self._project_instructions = project_instructions
        self._user_role = user_role
        self._skills = skills
        self._memory_block = memory_block
        self._mcp_tools = mcp_tools
        self._clock = clock

    def assemble(
        self,
        *,
        proof: str = "",
        mode: AgentMode = AgentMode.AGENT,
        working_dir: str = "",
        memory_query: str = "",
        project_dir: str = "",
    ) -> PromptContext:
        """Build one prompt context from the acquired runtime inputs"""
        working_directory = self._working_directory(working_dir)

        return PromptContext(
            model=self._model,
            mode=mode,
            working_directory=working_directory,
            date_text=self._clock().strftime("%Y-%m-%d"),
            platform_text=self._platform_text(),
            git_branch=self._git_branch(working_directory),
            project_instructions=self._project_instructions(project_dir or working_directory),
            skills=tuple(self._skills()),
            memory=self._memory_block(working_directory, memory_query),
            mcp_tools=tuple(self._mcp_tools()),
            user_role=self._user_role(),
            proof=proof,
            for_subagent=False,
        )

    def assemble_subagent(self, *, proof: str, working_dir: str, project_dir: str) -> PromptContext:
        """Build one subagent prompt context without catalog and memory blocks"""
        working_directory = self._working_directory(working_dir)

        return PromptContext(
            model=self._model,
            working_directory=working_directory,
            date_text=self._clock().strftime("%Y-%m-%d"),
            platform_text=self._platform_text(),
            git_branch=self._git_branch(working_directory),
            project_instructions=self._project_instructions(project_dir or working_directory),
            user_role=self._user_role(),
            proof=proof,
            for_subagent=True,
        )
