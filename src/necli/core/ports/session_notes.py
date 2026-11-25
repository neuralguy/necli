from pathlib import Path
from typing import Protocol

from necli.core.models.session import CompressionBoundary, Message


class SessionNotesSource(Protocol):
    """Expose the dialogue and compression used in continuity notes"""

    title: str

    @property
    def active_messages(self) -> list[Message]:
        """Return the dialogue after the latest compression"""
        ...

    @property
    def latest_compression(self) -> CompressionBoundary | None:
        """Return the most recent compression boundary"""
        ...


class SessionNotesRepository(Protocol):
    """Read notes for first-message assembly"""

    def read(self, *, session_dir: Path) -> str:
        """Return the notes block for a session directory"""
