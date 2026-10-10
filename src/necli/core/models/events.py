from dataclasses import dataclass
from typing import Literal

from necli.core.models.background import BackgroundJobSnapshot


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """Provide the common base type for published application events"""


@dataclass(frozen=True, slots=True)
class ResponseTruncated(AgentEvent):
    """Record why a response was truncated"""

    reason: str


@dataclass(frozen=True, slots=True)
class ContextPruned(AgentEvent):
    """Record context pruning facts"""

    feature: str
    blocks: int
    saved_chars: int


@dataclass(frozen=True, slots=True)
class BackgroundJobEvent(AgentEvent):
    """Describe a background job lifecycle change"""

    kind: Literal["started", "updated", "detached"]
    job: BackgroundJobSnapshot


@dataclass(frozen=True, slots=True)
class RetryScheduled(AgentEvent):
    """Record a scheduled retry"""

    attempt: int
    reason: str
