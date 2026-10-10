from dataclasses import dataclass

from necli.core.models.primitives import JsonValue
from necli.core.models.tools import ToolCall


@dataclass(frozen=True, slots=True)
class ModelMessage:
    """Carries a message and optional tool invocation data"""

    role: str
    content: JsonValue
    tool_call_id: str = ""
    name: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
