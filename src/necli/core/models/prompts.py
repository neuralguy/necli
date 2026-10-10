from dataclasses import dataclass
from pathlib import Path

from necli.core.models.agent import AgentMode, ModelSelection
from necli.core.models.skills import SkillSummary


@dataclass(frozen=True, slots=True)
class UserPrompt:
    """Describe one persisted named role prompt"""

    name: str
    path: Path
    text: str


@dataclass(frozen=True, slots=True)
class ExternalToolSummary:
    """Describe one external MCP tool with its server metadata"""

    full_name: str
    description: str
    server_id: str
    server_status: str = ""
    server_command: str = ""
    server_args: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PromptTemplates:
    """Hold immutable resource text supplied by composition"""

    role: str
    role_enforcement: str
    base: str
    mode_planning: str
    mode_swarm: str
    subagents_guide: str


@dataclass(frozen=True, slots=True)
class PromptContext:
    """Capture the explicit inputs of one system prompt build"""

    model: ModelSelection | None = None
    mode: AgentMode = AgentMode.AGENT
    working_directory: str = ""
    date_text: str = ""
    platform_text: str = ""
    git_branch: str = ""
    project_instructions: str = ""
    skills: tuple[SkillSummary, ...] = ()
    memory: str = ""
    mcp_tools: tuple[ExternalToolSummary, ...] = ()
    user_role: str | None = None
    proof: str = ""
    for_subagent: bool = False
