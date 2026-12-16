"""Scope expensive appearance lookups to one terminal rendering operation."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from necli.interfaces.cli.ui.configuration.legacy_read import (
    current_ui_settings,
    use_ui_settings,
)


class _FrameSettings:
    """Deduplicate reads without retaining mutable appearance across frames."""

    def __init__(self, source) -> None:
        self.source = source
        self._reads: dict[str, object] = {}

    def get(self, *, key: str, default=None):
        # A caller-provided fallback can vary between reads of a missing key.
        # Do not cache such a fallback under just the key name.
        if default is not None:
            return self.source.get(key=key, default=default)
        if key not in self._reads:
            self._reads[key] = self.source.get(key=key, default=None)
        return self._reads[key]

    def set_value(self, *, key: str, value) -> None:
        self._reads.clear()
        self.source.set_value(key=key, value=value)

    def set_values(self, *, values: dict[str, object]) -> None:
        """Apply a grouped change and discard any cached reads"""
        self._reads.clear()
        self.source.set_values(values=values)

    def __getattr__(self, name: str):
        return getattr(self.source, name)


@contextmanager
def use_ui_frame_snapshot() -> Iterator[None]:
    """Share a read-only appearance snapshot only until this render returns."""
    with use_ui_settings(settings=_FrameSettings(current_ui_settings())):
        yield
