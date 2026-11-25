from dataclasses import dataclass
from typing import Literal

from necli.core.models.background import BackgroundJobSnapshot, BackgroundJobState


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """Provide the common base type for published application events"""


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
class BackgroundJobProgress(AgentEvent):
    """Publish running job metadata so views can fetch output on demand"""

    job: BackgroundJobState
