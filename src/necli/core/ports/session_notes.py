from pathlib import Path
from typing import Protocol


class SessionNotesRepository(Protocol):
    """Read notes for first-message assembly"""

    def read(self, *, session_dir: Path) -> str:
        """Return the notes block for a session directory"""
