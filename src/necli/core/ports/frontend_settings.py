from typing import Literal, Protocol

PermissionDecisionValue = Literal["ask", "allow", "deny"]
PermissionScope = Literal["session", "process", "forever"]


class PermissionSettings(Protocol):
    """Read and manage scoped permission decisions"""

    def get_decision(self, *, tool: str) -> PermissionDecisionValue:
        """Read the effective decision for a tool"""

    def get_scope(self, *, tool: str) -> PermissionScope | None:
        """Read the scope of an effective decision"""

    def set_decision(self, *, tool: str, decision: PermissionDecisionValue, scope: PermissionScope) -> None:
        """Write one scoped permission decision"""

    def reset_tool(self, *, tool: str) -> None:
        """Reset one tool to confirmation without changing other tools"""

    def reset_session(self) -> None:
        """Clear session-scoped decisions"""

    def reset_all(self) -> None:
        """Clear every permission scope"""


class PinnedSessions(Protocol):
    """Read and toggle pinned session identifiers"""

    def get_pinned(self) -> set[str]:
        """Return the pinned identifiers"""

    def toggle(self, *, sid: str) -> bool:
        """Toggle one identifier and return its new state"""


class DisplaySettings(Protocol):
    """Read and manage full-output block preferences"""

    def get_full_blocks(self, *, compact: bool) -> set[str]:
        """Return blocks displayed in full"""

    def is_block_full(self, *, block_name: str, compact: bool) -> bool:
        """Report whether one block is displayed in full"""

    def set_full_blocks(self, *, compact: bool, blocks: set[str] | list[str]) -> None:
        """Persist the selected full-output blocks"""
