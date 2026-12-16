from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from necli.core.models.effects import ArtifactRef, ContextRetention, ResourceEffect, ToolMetrics
from necli.core.models.mode import AgentMode
from necli.core.models.primitives import JsonValue


@dataclass
class ToolCall:
    """Stores one tool invocation parsed from a model response"""

    command: str
    tool_name: str = "shell"
    args: dict[str, Any] = field(default_factory=dict)
    id: str = ""

    @property
    def is_shell(self) -> bool:
        """Whether this call uses the canonical shell tool."""
        return self.tool_name == "shell"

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
    result_kind: str = "text"
    data: Mapping[str, JsonValue] = field(default_factory=dict)
    effects: tuple[ResourceEffect, ...] = ()
    artifacts: tuple[ArtifactRef, ...] = ()
    metrics: ToolMetrics = ToolMetrics()
    source_call_id: str = ""
    model_output: str | None = None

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
class ToolPolicy:
    """Describes tool execution and context policies"""

    allowed_modes: frozenset[AgentMode]
    scheduling: Literal["parallel_safe", "serial"]
    stream_phase: Literal["inline", "after_stream"]
    background_capable: bool = False
    background_inspection: bool = False
    context_retention: ContextRetention = ContextRetention.NORMAL
    read_only: bool = False
    allowed_roles: frozenset[str] = frozenset()
    always_enabled: bool = False
    streamed_write_capable: bool = False
    delegation: bool = False


class ToolArgumentCheck(Protocol):
    """Check normalized tool arguments without runtime state"""

    def __call__(self, *, args: dict[str, Any]) -> str | None:
        """Return an error for an invalid argument combination"""
        ...


@dataclass(frozen=True, slots=True)
class ToolDescriptor:
    """Describes a tool's neutral semantic contract"""

    name: str
    description: str
    input_schema: Mapping[str, object]
    policy: ToolPolicy
    category: str
    result_kind: str = "text"
    nonblank_arguments: tuple[str, ...] = ()
    model_input_schema: Mapping[str, object] | None = None
    compact_model_schema: bool = False
    argument_error: ToolArgumentCheck | None = None


@dataclass(frozen=True, slots=True)
class ToolExecutionRecord:
    """Store a canonical invocation and its actual outcome for history policies"""

    call: ToolCall
    result: ToolResult
    round_index: int
    retention: ContextRetention = ContextRetention.NORMAL

    def to_dict(self) -> dict[str, Any]:
        """Serialize complete execution metadata without provider formatting"""
        result = asdict(self.result)

        if self.result.image_path is not None:
            result["image_path"] = str(self.result.image_path)

        if self.result.image_paths is not None:
            result["image_paths"] = [str(path) for path in self.result.image_paths]

        return {
            "call": asdict(self.call),
            "result": result,
            "round_index": self.round_index,
            "retention": self.retention.value,
        }

    @classmethod
    def from_dict(cls, *, data: Mapping[str, Any]) -> ToolExecutionRecord:
        """Restore typed execution metadata from internal history serialization"""
        result = dict(data["result"])

        if result["image_path"] is not None:
            result["image_path"] = Path(result["image_path"])

        if result["image_paths"] is not None:
            result["image_paths"] = [Path(path) for path in result["image_paths"]]

        result["effects"] = tuple(ResourceEffect(**effect) for effect in result["effects"])
        result["artifacts"] = tuple(ArtifactRef(**artifact) for artifact in result["artifacts"])
        result["metrics"] = ToolMetrics(**result["metrics"])
        return cls(
            call=ToolCall(**data["call"]),
            result=ToolResult(**result),
            round_index=data["round_index"],
            retention=ContextRetention(data["retention"]),
        )
