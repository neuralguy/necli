from dataclasses import dataclass
from pathlib import Path

from necli.core.models.agent import AgentMode
from necli.core.models.skills import SkillSummary


@dataclass(frozen=True, slots=True)
class UserPrompt:
    """Describe one persisted named role prompt"""

    name: str
    path: Path
    text: str


@dataclass(frozen=True, slots=True)
class PromptTemplates:
    """Hold immutable resource text supplied by composition"""

    role: str
    role_enforcement: str
    base: str
    mode_planning: str
    subagents_agent: str
    subagents_swarm: str


@dataclass(frozen=True, slots=True)
class PromptContext:
    """Capture the explicit inputs of one system prompt build"""

    mode: AgentMode = AgentMode.AGENT
    working_directory: str = ""
    date_text: str = ""
    platform_text: str = ""
    git_branch: str = ""
    project_instructions: str = ""
    skills: tuple[SkillSummary, ...] = ()
    user_role: str | None = None
    proof: str = ""
    for_subagent: bool = False
