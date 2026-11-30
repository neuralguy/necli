from necli.core.ports.frontend_settings import PermissionDecisionValue, PermissionScope
from necli.core.ports.settings import SettingsPort
from necli.infrastructure.configuration import display, permissions, pinned


class PermissionSettingsAdapter:
    """Manage existing scoped permission decisions"""

    def get_decision(self, *, tool: str) -> PermissionDecisionValue:
        """Read the effective tool decision"""
        return permissions.get_decision(tool=tool)

    def get_scope(self, *, tool: str) -> PermissionScope | None:
        """Read the effective decision scope"""
        return permissions.get_scope(tool=tool)

    def set_decision(self, *, tool: str, decision: PermissionDecisionValue, scope: PermissionScope) -> None:
        """Persist a scoped tool decision"""
        permissions.set_decision(tool=tool, decision=decision, scope=scope)

    def reset_tool(self, *, tool: str) -> None:
        """Clear a tool from all scopes"""
        permissions.reset_tool(tool=tool)

    def reset_session(self) -> None:
        """Clear session decisions"""
        permissions.reset_session()

    def reset_all(self) -> None:
        """Clear all decisions"""
        permissions.reset_all()


class PinnedSessionsAdapter:
    """Manage persisted pinned session identifiers"""

    def get_pinned(self) -> set[str]:
        """Return pinned identifiers"""
        return pinned.get_pinned()

    def toggle(self, *, sid: str) -> bool:
        """Toggle one pinned identifier"""
        return pinned.toggle(sid=sid)


class DisplaySettingsAdapter:
    """Manage full-output block preferences"""

    def __init__(self, *, settings: SettingsPort) -> None:
        """Bind display preferences to the frontend settings owner"""
        self._settings = settings

    def get_full_blocks(self, *, compact: bool) -> set[str]:
        """Read selected blocks for a display mode"""
        return display.get_full_blocks(settings=self._settings, compact=compact)

    def is_block_full(self, *, block_name: str, compact: bool) -> bool:
        """Report whether a block is expanded"""
        return display.is_block_full(settings=self._settings, block_name=block_name, compact=compact)

    def set_full_blocks(self, *, compact: bool, blocks: set[str] | list[str]) -> None:
        """Persist selected blocks"""
        display.set_full_blocks(settings=self._settings, compact=compact, blocks=blocks)
