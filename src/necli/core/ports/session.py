from typing import Protocol
from pathlib import Path

from necli.core.models.session import SessionSnapshot


class SessionRepository(Protocol):
    """Defines session snapshot persistence"""

    def load(self, session_id: str) -> SessionSnapshot | None:
        """Loads a snapshot by session identifier"""
        ...

    def save(self, snapshot: SessionSnapshot) -> None:
        """Persists a snapshot"""
        ...

    def rename(self, *, session_id: str, user_text: str) -> str:
        """Rename a new session and return its authoritative identity"""
        ...

    def location(self, *, session_id: str, create: bool = False) -> Path:
        """Return a repository-owned session location"""
        ...

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """Query persisted session summaries"""
        ...

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Query persisted usage statistics"""
        ...
