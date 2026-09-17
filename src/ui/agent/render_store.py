"""Persist terminal render events so session replay can rebuild the visible history

Classes:
    RenderItem - Stores one timestamped render event and its payload
        to_dict - Serializes the render event into persisted data
        from_dict - Reconstructs a render event from persisted data
    RenderStore - Stores render events in replay order
        __init__ - Initializes an empty render-event list
        add - Appends one typed render event
        add_user - Appends one user-message render event
        add_assistant_block - Appends one assistant-response render event
        add_tool - Appends one completed tool render event
        add_scan_group - Appends one combined read and grep render event
        add_command_only - Appends one tool-call render event without a result
        add_plan - Appends one plan snapshot render event
        add_reasoning - Appends one raw reasoning-content event
        update_reasoning - Replaces raw reasoning content in an existing event
        to_dict - Serializes the complete render store
        from_dict - Reconstructs a render store from persisted data
        clear - Removes all stored render events
        __len__ - Returns the number of stored render events

Functions:
    _serialize_tool_call - Converts one tool call into persisted render data
    deserialize_tool_call - Reconstructs one tool call from persisted render data
    _serialize_tool_result - Converts one tool result into persisted render data
    deserialize_tool_result - Reconstructs one tool result from persisted render data
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import tools


@dataclass
class RenderItem:
    """Store one timestamped render event and its payload"""

    kind: str
    payload: dict
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        """Serialize the render event into persisted data"""
        return {"kind": self.kind, "payload": self.payload, "ts": self.ts}

    @classmethod
    def from_dict(cls, d: dict) -> RenderItem:
        """Reconstruct a render event from persisted data"""
        return cls(
            kind=d.get("kind", "unknown"),
            payload=d.get("payload", {}) or {},
            ts=float(d.get("ts", time.time())),
        )


def _serialize_tool_call(call: tools.ToolCall) -> dict:
    """Convert one tool call into persisted render data"""
    return {
        "command": call.command,
        "tool_name": call.tool_name,
        "args": dict(call.args or {}),
    }


def deserialize_tool_call(d: dict) -> tools.ToolCall:
    """Reconstruct one tool call from persisted render data"""
    return tools.ToolCall(
        command=d.get("command", ""),
        tool_name=d.get("tool_name", ""),
        args=dict(d.get("args") or {}),
    )


def _serialize_tool_result(result: tools.ToolResult) -> dict:
    """Convert one tool result into persisted render data"""
    out = {
        "name": result.name,
        "status": result.status,
        "output": result.output,
        "exit_code": result.exit_code,
        "command": result.command,
        "elapsed": float(result.elapsed or 0.0),
        "full_content": bool(getattr(result, "full_content", False)),
        "fatal": bool(getattr(result, "fatal", False)),
    }
    img = getattr(result, "image_path", None)

    if img is not None:
        out["image_path"] = str(img)

    imgs = getattr(result, "image_paths", None)

    if imgs:
        out["image_paths"] = [str(p) for p in imgs]

    ls = getattr(result, "line_starts", None)

    if ls:
        out["line_starts"] = list(ls)

    patch_changes = getattr(result, "patch_changes", None)

    if patch_changes:
        out["patch_changes"] = [
            dict(change) for change in patch_changes if isinstance(change, dict)
        ]

    return out


def deserialize_tool_result(d: dict) -> tools.ToolResult:
    """Reconstruct one tool result from persisted render data"""
    r = tools.ToolResult(
        name=d.get("name", "unknown"),
        status=d.get("status", "ok"),
        output=d.get("output", ""),
        exit_code=int(d.get("exit_code", 0) or 0),
        command=d.get("command", ""),
    )
    r.elapsed = float(d.get("elapsed", 0.0) or 0.0)
    r.full_content = bool(d.get("full_content", False))
    r.fatal = bool(d.get("fatal", False))
    img = d.get("image_path")

    if img:
        r.image_path = Path(img)

    imgs = d.get("image_paths")

    if imgs:
        r.image_paths = [Path(p) for p in imgs]

    ls = d.get("line_starts")

    if ls:
        r.line_starts = [int(x) for x in ls]

    patch_changes = d.get("patch_changes")

    if isinstance(patch_changes, list):
        r.patch_changes = [
            dict(change) for change in patch_changes if isinstance(change, dict)
        ]

    return r


class RenderStore:
    """Store render events in replay order"""

    def __init__(self):
        """Initialize an empty render-event list"""
        self.items: list[RenderItem] = []

    def add(self, kind: str, payload: dict) -> RenderItem:
        """Append one typed render event"""
        item = RenderItem(kind=kind, payload=payload)
        self.items.append(item)
        return item

    def add_user(self, text: str, status: str = "", time_str: str = "") -> RenderItem:
        """Append one user-message render event"""
        return self.add(
            kind="user",
            payload={"text": text, "status": status, "time": time_str},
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
        self, call: tools.ToolCall, result: tools.ToolResult | None, subtitle: str = ""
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
        self, pairs: list[tuple[tools.ToolCall, tools.ToolResult]]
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

    def add_command_only(self, call: tools.ToolCall, subtitle: str = "") -> RenderItem:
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
        item.payload["text"] = text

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

    def clear(self) -> None:
        """Remove all stored render events"""
        self.items.clear()

    def __len__(self) -> int:
        """Return the number of stored render events"""
        return len(self.items)
