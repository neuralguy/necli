from collections.abc import Mapping
from dataclasses import dataclass, field

from necli.core.models.agent import TokenUsage
from necli.core.models.events import AgentEvent
from necli.core.models.messages import ModelMessage


@dataclass(frozen=True, slots=True)
class ModelRetryScheduled(AgentEvent):
    """Describes a retry scheduled after a failed model attempt"""

    attempt: int
    total: int
    error: Exception | str
    delay: float


@dataclass(frozen=True, slots=True)
class ModelRetryAttempted(AgentEvent):
    """Describes a model attempt about to be retried"""

    attempt: int
    total: int
    error: Exception | str


class ModelEvent:
    """Marks a normalized event from a model conversation"""


@dataclass(frozen=True, slots=True)
class TextDelta(ModelEvent):
    """Carries a generated text fragment"""

    text: str


@dataclass(frozen=True, slots=True)
class ReasoningDelta(ModelEvent):
    """Carries a reasoning text fragment"""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallDelta(ModelEvent):
    """Carries a partial tool invocation"""

    index: int
    id: str = ""
    name: str = ""
    args_chunk: str = ""
    reset: bool = False
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class UsageUpdate(ModelEvent):
    """Carries updated token usage"""

    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class Completed(ModelEvent):
    """Carries a completed model message"""

    message: ModelMessage
    stop_reason: str = ""
    usage: TokenUsage = TokenUsage()
    metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Failed(ModelEvent):
    """Carries a model conversation failure"""

    error: Exception
