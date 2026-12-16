from __future__ import annotations

import asyncio
import time
from copy import deepcopy
from dataclasses import dataclass, field

from necli.application.sessions.transcript import deserialize_tool_call as deserialize_tool_call
from necli.application.sessions.transcript import deserialize_tool_result as deserialize_tool_result
from necli.application.sessions.transcript import serialize_tool_call as _serialize_tool_call
from necli.application.sessions.transcript import serialize_tool_result as _serialize_tool_result
from necli.core.models.archive import ArchivedMapping
from necli.core.models.tools import ToolCall, ToolResult


@dataclass
class RenderItem:
    """Store one timestamped render event and its payload"""

    kind: str
    payload: dict
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Serialize the render event into persisted data"""
        payload = self.payload

        if isinstance(payload, ArchivedMapping):
            payload = payload.materialize()

        return {"kind": self.kind, "payload": payload, "ts": self.ts}

    @classmethod
    def from_dict(cls, d: dict) -> RenderItem:
        """Reconstruct a render event from persisted data"""
        return cls(
            kind=d.get("kind", "unknown"),
            payload=d.get("payload", {}) or {},
            ts=float(d.get("ts", time.time())),
        )


class RenderStore:
    """Store render events in replay order"""

    def __init__(self):
        """Initialize an empty render-event list"""
        self.items: list[RenderItem] = []
        self.archive_session = None

    def add(self, kind: str, payload: dict) -> RenderItem:
        """Append one typed render event"""
        if self.archive_session is not None:
            reference, = self.archive_session.archive_payloads(payloads=(payload,))
            payload = ArchivedMapping(metadata={}, reference=reference)

        item = RenderItem(kind=kind, payload=payload)
        self.items.append(item)
        return item

    def add_user(self, text: str, time_str: str = "") -> RenderItem:
        """Append one user-message render event"""
        return self.add(
            kind="user",
            payload={"text": text, "time": time_str},
        )

    def add_assistant_block(
        self, text: str, subtitle: str = "", message_num: int = 0
    ) -> RenderItem:
        """Append one assistant-response render event"""
        return self.add(
            kind="assistant",
            payload={
                "text": text,
                "subtitle": subtitle,
                "message_num": int(message_num),
            },
        )

    def add_tool(
        self, call: ToolCall, result: ToolResult | None, subtitle: str = ""
    ) -> RenderItem:
        """Append one completed tool render event"""
        serialized_result = None

        if result is not None:
            serialized_result = _serialize_tool_result(result=result)

        return self.add(
            kind="tool",
            payload={
                "call": _serialize_tool_call(call=call),
                "result": serialized_result,
                "subtitle": subtitle,
            },
        )

    def add_scan_group(
        self, pairs: list[tuple[ToolCall, ToolResult]]
    ) -> RenderItem:
        """Append one combined read and grep render event"""
        return self.add(
            kind="scan_group",
            payload={
                "pairs": [
                    {
                        "call": _serialize_tool_call(call=call),
                        "result": _serialize_tool_result(result=result),
                    }
                    for call, result in pairs
                ]
            },
        )

    def add_command_only(self, call: ToolCall, subtitle: str = "") -> RenderItem:
        """Append one tool-call render event without a result"""
        return self.add(
            kind="command_only",
            payload={"call": _serialize_tool_call(call=call), "subtitle": subtitle},
        )

    def add_plan(
        self,
        plan_snapshot: dict,
        action: str = "",
        focus_index: int | None = None,
    ) -> RenderItem:
        """Append one plan snapshot render event"""
        payload = {"plan": plan_snapshot}

        if action:
            payload["action"] = action

        if focus_index is not None:
            payload["focus_index"] = int(focus_index)

        return self.add(kind="plan", payload=payload)

    def add_reasoning(self, text: str) -> RenderItem:
        """Append one raw reasoning-content event"""
        return self.add(kind="reasoning", payload={"text": text})

    def update_reasoning(self, item: RenderItem, text: str) -> None:
        """Replace raw reasoning content in an existing event"""
        if isinstance(item.payload, ArchivedMapping):
            reference, = self.archive_session.archive_payloads(payloads=({"text": text},))
            item.payload = ArchivedMapping(metadata={}, reference=reference)
        else:
            item.payload = {"text": text}

    def to_dict(self) -> dict:
        """Serialize the complete render store"""
        return {"version": 1, "items": [it.to_dict() for it in self.items]}

    @classmethod
    def from_dict(cls, d: dict) -> RenderStore:
        """Reconstruct a render store from persisted data"""
        store = cls()

        if not isinstance(d, dict):
            return store

        for raw in d.get("items") or []:
            if isinstance(raw, dict):
                store.items.append(RenderItem.from_dict(raw))

        return store

    async def archive(self, *, session) -> None:
        """Persist a batch of render payloads off-loop and then release their live copies"""
        pending = [(item, item.payload) for item in self.items if not isinstance(item.payload, ArchivedMapping)]

        if pending:
            references = await asyncio.to_thread(
                session.archive_payloads, payloads=tuple(deepcopy(x=payload) for _, payload in pending),
            )

            for (item, payload), reference in zip(pending, references, strict=True):
                if item.payload is payload:
                    item.payload = ArchivedMapping(metadata={}, reference=reference)

        self.archive_session = session

    def clear(self) -> None:
        """Remove all stored render events"""
        self.items.clear()
        self.archive_session = None

    def __len__(self) -> int:
        """Return the number of stored render events"""
        return len(self.items)
