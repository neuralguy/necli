from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Literal

from necli.core.models.primitives import JsonValue


@dataclass(frozen=True, slots=True)
class ResourceEffect:
    """Records a resource operation and optional range"""

    kind: Literal[
        "read", "create", "modify", "delete", "network_read", "external_write", "process", "unknown"
    ]
    resource: str = ""
    start: int | None = None
    end: int | None = None
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """Identifies an output artifact"""

    kind: str
    path: str = ""
    summary: str = ""


@dataclass(frozen=True, slots=True)
class ToolMetrics:
    """Carries tool execution timing and retry counts"""

    elapsed: float = 0.0
    retries: int = 0


class ContextRetention(str, Enum):
    """Names the context retention policies"""

    NORMAL = "normal"
    PERSISTENT = "persistent"
    EPHEMERAL = "ephemeral"
