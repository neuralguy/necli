from __future__ import annotations

from typing import Protocol


class PluginManager(Protocol):
    """Manage installed instruction and integration packages"""

    def list(self) -> list[dict]:
        """Return installed plugin metadata and enabled state"""
        ...

    def install(self, *, source: str) -> dict:
        """Install a local package, Git repository, or marketplace entry"""
        ...

    def update(self, *, name: str) -> dict:
        """Reinstall a package from its recorded source"""
        ...

    def remove(self, *, name: str) -> None:
        """Remove an installed package"""
        ...

    def set_enabled(self, *, name: str, enabled: bool) -> None:
        """Persist package enablement"""
        ...

    def marketplaces(self) -> list[dict]:
        """Return registered marketplaces"""
        ...

    def add_marketplace(self, *, source: str) -> dict:
        """Register a marketplace from a local directory or Git repository"""
        ...

    def remove_marketplace(self, *, name: str) -> None:
        """Remove a registered marketplace"""
        ...

    def discover(self, *, name: str) -> list[dict]:
        """Read the current catalog of a registered marketplace"""
        ...
