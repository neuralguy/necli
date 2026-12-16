from __future__ import annotations

from threading import RLock
from typing import cast

from necli.core.ports.frontend_settings import PermissionDecisionValue, PermissionScope
from necli.infrastructure.persistence import settings_store


class PermissionSettingsAdapter:
    """Keep temporary permission decisions with the runtime that granted them"""

    def __init__(self) -> None:
        """Start without any temporary decisions"""
        self._session: dict[str, object] = {}
        self._process: dict[str, object] = {}
        self._lock = RLock()

    def _lookup(self, *, tool: str) -> tuple[PermissionDecisionValue, PermissionScope] | None:
        """Resolve the highest-priority explicit or wildcard decision"""
        with self._lock:
            forever = settings_store.get(key="tool_permissions", default={})
            stores: tuple[tuple[PermissionScope, dict[str, object]], ...] = (
                ("session", self._session), ("process", self._process), ("forever", forever or {}),
            )

            for scope, store in stores:
                for name in (tool, "*"):
                    decision = store.get(name)

                    if decision in ("ask", "allow", "deny"):
                        return cast(PermissionDecisionValue, decision), scope

        return None

    def get_decision(self, *, tool: str) -> PermissionDecisionValue:
        """Return the effective decision for a tool"""
        found = self._lookup(tool=tool)

        if found is None:
            return "ask"

        return found[0]

    def get_scope(self, *, tool: str) -> PermissionScope | None:
        """Return the scope that provided the decision"""
        found = self._lookup(tool=tool)

        if found is None:
            return None

        return found[1]

    def set_decision(self, *, tool: str, decision: PermissionDecisionValue, scope: PermissionScope) -> None:
        """Set or clear a decision in one scope"""
        with self._lock:
            if scope == "session":
                if decision == "ask":
                    self._session.pop(tool, None)
                else:
                    self._session[tool] = decision

                return

            if scope == "process" and decision == "ask":
                self._process.pop(tool, None)
                return

            if decision != "ask":
                if tool == "*":
                    self._session.clear()
                else:
                    self._session.pop(tool, None)

            if scope == "process":
                self._process[tool] = decision
                return

            if decision != "ask":
                if tool == "*":
                    self._process.clear()
                else:
                    self._process.pop(tool, None)

            with settings_store.edit_object(key="tool_permissions") as forever:
                if decision == "ask":
                    forever.pop(tool, None)
                else:
                    forever[tool] = decision

    def reset_tool(self, *, tool: str) -> None:
        """Require confirmation for one tool even under an existing wildcard"""
        with self._lock, settings_store.edit_object(key="tool_permissions") as forever:
            for store in (self._session, self._process, forever):
                if tool != "*" and "*" in store:
                    store[tool] = "ask"
                else:
                    store.pop(tool, None)

    def reset_session(self) -> None:
        """Clear session decisions in this runtime"""
        with self._lock:
            self._session.clear()

    def reset_all(self) -> None:
        """Clear this runtime's temporary decisions and the shared permanent rules"""
        with self._lock:
            self._session.clear()
            self._process.clear()
            settings_store.set_value(key="tool_permissions", value={})
