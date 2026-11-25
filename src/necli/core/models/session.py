import time
import uuid
from dataclasses import dataclass, field

Usage = dict[str, int | float]


class Message:
    """Represent one persisted message in a session history

    The identifier fields support branched histories, attachments describe linked
    files, tool results retain replay metadata, tokens contain the billable total,
    and usage retains provider metrics
    """

    __slots__ = (
        "attachments",
        "content",
        "duration",
        "id",
        "model",
        "parent_id",
        "reasoning",
        "role",
        "timestamp",
        "tokens",
        "tool_results",
        "tool_calls",
        "usage",
    )

    def __init__(
        self,
        role: str,
        content: str,
        model: str = "",
        timestamp: float | None = None,
        tokens: int | None = None,
        duration: float | None = None,
        usage: dict | None = None,
        id: str | None = None,
        parent_id: str | None = None,
        attachments: list | None = None,
        reasoning: str = "",
        tool_results: list[dict] | None = None,
        tool_calls: list[dict] | None = None,
    ):
        """Initialize a message with supplied token accounting"""
        self.role = role
        self.content = content
        self.model = model

        if timestamp is None:
            self.timestamp = time.time()
        else:
            self.timestamp = timestamp

        self.duration = duration
        self.usage = usage or None
        self.id = id or uuid.uuid4().hex[:12]
        self.parent_id = parent_id
        self.attachments = list(attachments or [])
        self.reasoning = reasoning or ""
        self.tool_results = [dict(result) for result in tool_results or []]
        self.tool_calls = [dict(call) for call in tool_calls or []]

        if tokens is not None:
            self.tokens = tokens
        else:
            self.tokens = 0

    def to_dict(self) -> dict:
        """Serialize the message to its persisted dictionary form"""
        d = {
            "id": self.id,
            "role": self.role,
            "content": self.content,
            "model": self.model,
            "timestamp": self.timestamp,
            "tokens": self.tokens,
        }

        if self.parent_id:
            d["parent_id"] = self.parent_id

        if self.attachments:
            d["attachments"] = list(self.attachments)

        if self.reasoning:
            d["reasoning"] = self.reasoning

        if self.tool_results:
            d["tool_results"] = [dict(result) for result in self.tool_results]

        if self.tool_calls:
            d["tool_calls"] = [dict(call) for call in self.tool_calls]

        if self.duration is not None:
            d["duration"] = round(self.duration, 2)

        if self.usage:
            d["usage"] = self.usage

        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Message":
        """Validate and deserialize a persisted message dictionary"""
        role = d.get("role")
        content = d.get("content")

        if not isinstance(role, str) or not isinstance(content, str):
            raise ValueError("message role/content must be strings")

        timestamp = d.get("timestamp", time.time())
        tokens = d.get("tokens")
        duration = d.get("duration")

        try:
            timestamp = float(timestamp)

            if tokens is not None:
                tokens = int(tokens)

            if duration is not None:
                duration = float(duration)
        except (TypeError, ValueError) as e:
            raise ValueError(f"invalid message numeric field: {e}") from e

        usage = d.get("usage")

        if usage is not None and not isinstance(usage, dict):
            raise ValueError("message usage must be an object")

        attachments = d.get("attachments")

        if attachments is not None and not isinstance(attachments, list):
            raise ValueError("message attachments must be a list")

        tool_calls = d.get("tool_calls")

        if tool_calls is not None and (not isinstance(tool_calls, list) or not all(isinstance(call, dict) for call in tool_calls)):
            raise ValueError("message tool_calls must be a list of objects")

        tool_results = d.get("tool_results")

        if tool_results is not None and (
            not isinstance(tool_results, list)
            or not all(isinstance(result, dict) for result in tool_results)
        ):
            raise ValueError("message tool_results must be a list of objects")

        message_id = None

        if d.get("id"):
            message_id = str(d["id"])

        parent_id = None

        if d.get("parent_id"):
            parent_id = str(d["parent_id"])

        return cls(
            role=role,
            content=content,
            model=str(d.get("model") or ""),
            timestamp=timestamp,
            tokens=tokens,
            duration=duration,
            usage=usage,
            id=message_id,
            parent_id=parent_id,
            attachments=attachments,
            reasoning=str(d.get("reasoning") or ""),
            tool_results=tool_results,
            tool_calls=tool_calls,
        )


class CompressionBoundary:
    """Store a compression summary and its archived message boundary"""

    __slots__ = ("compression_type", "id", "model", "round_count", "summary", "through_message_id", "timestamp")

    def __init__(self, summary: str, through_message_id: str, compression_type: str, round_count: int, model: str = "", timestamp: float | None = None, id: str | None = None):
        """Initialize a validated compression boundary"""
        if compression_type not in {"full", "partial"}:
            raise ValueError(f"invalid compression type: {compression_type!r}")

        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("compression summary must be a non-empty string")

        if not isinstance(through_message_id, str) or not through_message_id:
            raise ValueError("compression through_message_id must be a non-empty string")

        if isinstance(round_count, bool) or not isinstance(round_count, int) or round_count < 0:
            raise ValueError("compression round_count must be a non-negative integer")

        if id is None:
            self.id = uuid.uuid4().hex[:12]
        else:
            self.id = id

        if timestamp is None:
            self.timestamp = time.time()
        else:
            self.timestamp = float(timestamp)

        self.model = str(model or "")
        self.summary = summary
        self.compression_type = compression_type
        self.through_message_id = through_message_id
        self.round_count = round_count

    def to_dict(self) -> dict:
        """Serialize the boundary for persisted history"""
        return {"id": self.id, "timestamp": self.timestamp, "model": self.model, "summary": self.summary, "type": self.compression_type, "through_message_id": self.through_message_id, "round_count": self.round_count}

    @classmethod
    def from_dict(cls, data: dict) -> "CompressionBoundary":
        """Restore a validated persisted compression boundary"""
        if not isinstance(data, dict):
            raise ValueError("compression record must be an object")

        record_id = data.get("id")

        if not isinstance(record_id, str) or not record_id:
            raise ValueError("compression id must be a non-empty string")

        try:
            timestamp = float(data.get("timestamp"))
        except (TypeError, ValueError) as error:
            raise ValueError(f"invalid compression timestamp: {error}") from error

        return cls(id=record_id, timestamp=timestamp, model=str(data.get("model") or ""), summary=data.get("summary"), compression_type=data.get("type"), through_message_id=data.get("through_message_id"), round_count=data.get("round_count"))


@dataclass(frozen=True, slots=True)
class SessionSearchMatch:
    """Identify an archived message and its matching text excerpt"""

    session_id: str
    title: str
    working_dir: str
    history_path: str
    message_id: str
    role: str
    timestamp: float
    snippet: str


@dataclass(frozen=True, slots=True)
class SessionSearchResult:
    """Return one search page with continuation and archive read failures"""

    matches: tuple[SessionSearchMatch, ...]
    has_more: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """Capture archived messages and session metadata"""

    session_id: str
    messages: tuple[Message, ...]
    metadata: dict = field(default_factory=dict)
