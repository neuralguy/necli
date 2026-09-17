"""Defines typed value objects for agent runs.

Classes:
    AgentMode - Names the operating modes selected when an agent run is created
    TurnState - Names the lifecycle states used by the turn state machine
    UserRequest - Carries user text and image paths into an agent run
    ModelSelection - Identifies the provider model selected for an agent run
    TokenUsage - Carries normalized token accounting from a provider response
    TurnResult - Carries the completed turn outcome to its caller
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

from tools.runtime.models import ToolResult


class AgentMode(str, Enum):
    """Names the operating modes selected when an agent run is created"""

    AGENT = "agent"
    PLANNING = "planning"
    SWARM = "swarm"


class TurnState(Enum):
    """Names the lifecycle states used by the turn state machine"""

    CREATED = auto()
    PREPARING = auto()
    REQUESTING_MODEL = auto()
    PROCESSING_RESPONSE = auto()
    EXECUTING_TOOLS = auto()
    WAITING_BACKGROUND = auto()
    FINALIZING = auto()
    COMPLETED = auto()
    INTERRUPTED = auto()
    FAILED = auto()


@dataclass(frozen=True, slots=True)
class UserRequest:
    """Carries user text and image paths into an agent run"""

    text: str
    images: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class ModelSelection:
    """Identifies the provider model selected for an agent run"""

    provider_id: str
    model_id: str
    display_name: str = ""


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Carries normalized token accounting from a provider response"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0


@dataclass(frozen=True, slots=True)
class TurnResult:
    """Carries the completed turn outcome to its caller"""

    text: str
    state: TurnState
    usage: TokenUsage = TokenUsage()
    tool_results: tuple[ToolResult, ...] = ()
    interrupted: bool = False
