import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, field

from necli.core.models.archive import ArchivedMapping, ArchiveReference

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
        "intermediate",
        "model",
        "parent_id",
        "reasoning",
        "role",
        "synthetic",
        "timestamp",
        "tokens",
        "tool_calls",
        "tool_results",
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
        synthetic: bool = False,
        intermediate: bool = False,
    ):
        """Initialize a message with supplied token accounting"""
        self.role = role
        self.synthetic = bool(synthetic)
        self.intermediate = intermediate
        self.content = content
        self.model = model

        if timestamp is None:
            self.timestamp = time.time()
        else:
            self.timestamp = timestamp

        self.duration = duration
        self.usage = usage or None
        self.id = id or uuid.uuid4().hex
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

        if self.synthetic:
            d["synthetic"] = True

        if self.intermediate:
            d["intermediate"] = True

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
            synthetic=d.get("synthetic") is True,
            intermediate=d.get("intermediate") is True,
        )


class ArchivedMessage(Message):
    """Retain message accounting while fetching immutable payload fields on demand"""

    __slots__ = ("archive_reference", "archived_result_ids")

    def __init__(self, *, metadata: dict, reference: ArchiveReference):
        """Restore metadata without reading archived message contents"""
        metadata = dict(metadata)
        self.archived_result_ids = metadata.pop("archived_result_ids", [])
        super().__init__(content="", **metadata)
        self.archive_reference = reference

    def __getattribute__(self, name: str):
        """Read archived contents without retaining a second resident copy"""
        if name in {"content", "reasoning", "attachments", "tool_results", "tool_calls"}:
            reference = object.__getattribute__(self, "archive_reference")

            if reference is not None:
                defaults = {"content": "", "reasoning": "", "attachments": [], "tool_results": [], "tool_calls": []}
                return reference.load().get(name, defaults[name])

        return super().__getattribute__(name)

    def __setattr__(self, name: str, value) -> None:
        """Materialize an explicitly edited archive message independently"""
        if name in {"content", "reasoning", "attachments", "tool_results", "tool_calls"} and hasattr(self, "archive_reference"):
            reference = object.__getattribute__(self, "archive_reference")

            if reference is not None:
                payload = reference.load()
                object.__setattr__(self, "archive_reference", None)

                for field_name in ("content", "reasoning", "attachments", "tool_results", "tool_calls"):
                    object.__setattr__(self, field_name, payload.get(field_name, getattr(self, field_name)))

        super().__setattr__(name, value)

    def to_dict(self) -> dict:
        """Read an explicit full message once while preserving current accounting"""
        if self.archive_reference is None:
            return super().to_dict()

        payload = self.archive_reference.load()
        payload.update({name: value for name, value in self.archive_metadata().items() if name != "archived_result_ids"})
        return Message.from_dict(d=payload).to_dict()

    def archive_metadata(self) -> dict:
        """Return compact identity and accounting without loading payloads"""
        return {**{name: getattr(self, name) for name in Message.__slots__ if name not in {"content", "reasoning", "attachments", "tool_results", "tool_calls"}}, "archived_result_ids": self.archived_result_ids}

    def __deepcopy__(self, memo: dict) -> Message:
        """Copy resident metadata and share only immutable archive addresses"""
        if self.archive_reference is None:
            return Message.from_dict(d=deepcopy(x=self.to_dict(), memo=memo))

        return ArchivedMessage(metadata=deepcopy(x=self.archive_metadata(), memo=memo), reference=self.archive_reference)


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
class SubagentRunArchive:
    """Hold the archived task and frontend logs from one completion checkpoint"""

    task: ArchivedMapping
    terminal: dict | None
    telegram: tuple[ArchiveReference, ...]


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """Capture archived messages and session metadata"""

    session_id: str
    messages: tuple[Message, ...]
    metadata: dict = field(default_factory=dict)
