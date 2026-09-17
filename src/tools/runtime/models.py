"""This module defines tool calls and tool results

Classes:
    ToolCall - Stores one tool invocation parsed from a model response
        __repr__ - Returns a compact debugging representation of the tool invocation
    ToolResult - Stores the outcome of one tool invocation
        to_dict - Returns the result fields required in a model tool-result message
    BackgroundTaskNotification - Carries a completed background shell event until provider serialization
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


@dataclass
class ToolCall:
    """Stores one tool invocation parsed from a model response"""

    command: str
    tool_name: str = "shell"
    args: dict[str, Any] = field(default_factory=dict)
    id: str = ""

    def __repr__(self) -> str:
        """Return a compact debugging representation of the tool invocation"""
        preview = self.command[:80].replace("\n", "\\n")
        return f"ToolCall({self.tool_name}, command={preview!r})"


@dataclass
class ToolResult:
    """Stores the outcome of one tool invocation"""

    name: str
    status: Literal["ok", "error"]
    output: str
    exit_code: int = 0
    command: str = ""
    image_path: Path | None = None
    image_paths: list[Path] | None = None
    elapsed: float = 0.0
    full_content: bool = False
    fatal: bool = False
    line_starts: list[int] | None = None
    patch_changes: list[dict[str, Any]] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the result fields required in a model tool-result message"""
        d = {
            "name": self.name,
            "status": self.status,
            "output": self.output,
            "exit_code": self.exit_code,
            "command": self.command,
        }

        if self.full_content:
            d["full_content"] = True

        if self.line_starts:
            d["line_starts"] = list(self.line_starts)

        if self.patch_changes:
            d["patch_changes"] = [dict(change) for change in self.patch_changes]

        return d


@dataclass(frozen=True, slots=True)
class BackgroundTaskNotification:
    """Carry a completed background shell event until provider serialization"""

    task_id: str
    source_tool_call_id: str
    status: str
    exit_code: int
    elapsed_seconds: float
    command: str
    cwd: str
    output: str
