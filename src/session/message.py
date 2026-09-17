"""Define the persisted message model used by session history

Classes:
    Message: Represent one persisted message in a session history
        __init__: Initialize a message and derive its token count when needed
        to_dict: Serialize the message to its persisted dictionary form
        from_dict: Validate and deserialize a persisted message dictionary
"""

import time
import uuid

from session.tokens import count_tokens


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
    ):
        """Initialize a message and derive its token count when needed"""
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

        if tokens is not None:
            self.tokens = tokens
        elif self.usage:
            if role == "assistant":
                self.tokens = int(self.usage.get("output") or 0) or count_tokens(
                    text=content,
                    model=model,
                )
            else:
                self.tokens = count_tokens(text=content, model=model)
        else:
            self.tokens = count_tokens(text=content, model=model)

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
        )
