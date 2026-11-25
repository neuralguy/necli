from __future__ import annotations

import threading
from typing import Literal

from necli.infrastructure import configuration as config
from necli.infrastructure.configuration._sync import synchronized

Decision = Literal["ask", "allow", "deny"]
Scope = Literal["session", "process", "forever"]

_PROCESS: dict[str, Decision] = {}
_SESSION: dict[str, Decision] = {}
_LOCK = threading.RLock()




@synchronized(_LOCK)
def _forever_all() -> dict[str, Decision]:
    """Read valid permanent permission decisions"""
    raw = config.get(key="tool_permissions", default={})
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if v in ("ask", "allow", "deny")}


@synchronized(_LOCK)
def _set_forever(tool: str, decision: Decision) -> None:
    """Persist one permanent permission decision"""
    all_ = _forever_all()
    if decision == "ask":
        all_.pop(tool, None)
    else:
        all_[tool] = decision
    config.set_value(key="tool_permissions", value=all_)




@synchronized(_LOCK)
def _lookup(tool: str) -> tuple[Decision, Scope] | None:
    """Resolve the highest-priority explicit or wildcard decision"""
    stores: tuple[tuple[Scope, dict[str, Decision]], ...] = (
        ("session", _SESSION),
        ("process", _PROCESS),
        ("forever", _forever_all()),
    )

    for scope, store in stores:
        if tool in store:
            return store[tool], scope
        if "*" in store:
            return store["*"], scope
    return None


@synchronized(_LOCK)
def get_decision(tool: str) -> Decision:
    """Return the effective decision for a tool"""
    found = _lookup(tool=tool)

    if found is None:
        return "ask"

    return found[0]


@synchronized(_LOCK)
def get_scope(tool: str) -> Scope | None:
    """Return the scope providing a tool's effective decision"""
    found = _lookup(tool=tool)

    if found is None:
        return None

    return found[1]


@synchronized(_LOCK)
def set_decision(tool: str, decision: Decision, scope: Scope) -> None:
    """Store or clear a decision in one scope"""

    if decision == "ask":
        if scope == "session":
            _SESSION.pop(tool, None)
        elif scope == "process":
            _PROCESS.pop(tool, None)
        else:
            _set_forever(tool=tool, decision="ask")
        return

    if scope == "session":
        _SESSION[tool] = decision
    elif scope == "process":
        if tool == "*":
            _SESSION.clear()
        else:
            _SESSION.pop(tool, None)
        _PROCESS[tool] = decision
    else:
        if tool == "*":
            _SESSION.clear()
            _PROCESS.clear()
        else:
            _SESSION.pop(tool, None)
            _PROCESS.pop(tool, None)
        _set_forever(tool=tool, decision=decision)


@synchronized(_LOCK)
def reset_tool(tool: str) -> None:
    """Clear one tool from every permission scope"""
    _SESSION.pop(tool, None)
    _PROCESS.pop(tool, None)
    _set_forever(tool=tool, decision="ask")


@synchronized(_LOCK)
def reset_session() -> None:
    """Clear session-scoped permission decisions"""
    _SESSION.clear()


@synchronized(_LOCK)
def reset_all() -> None:
    """Clear every permission scope"""
    _SESSION.clear()
    _PROCESS.clear()
    config.set_value(key="tool_permissions", value={})
