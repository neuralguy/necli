from datetime import date
from pathlib import Path
from typing import Protocol

from necli.core.models.session import SessionSearchResult, SessionSnapshot


class SessionRepository(Protocol):
    """Defines session snapshot persistence"""

    def load(self, session_id: str) -> SessionSnapshot | None:
        """Loads a snapshot by session identifier"""
        ...

    def save(self, snapshot: SessionSnapshot) -> None:
        """Persists a snapshot"""
        ...

    def append_event(self, *, session_id: str, event: dict) -> None:
        """Durably append incremental history or replace pending round activity"""
        ...

    def rename(self, *, session_id: str, user_text: str) -> str:
        """Rename a new session and return its authoritative identity"""
        ...

    def delete(self, *, session_id: str) -> None:
        """Delete a persisted session"""
        ...

    def location(self, *, session_id: str, create: bool = False) -> Path:
        """Return a repository-owned session location"""
        ...

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """Query persisted session summaries"""
        ...

    def search(
        self, *, query: str, exclude_session_id: str, date_from: date | None,
        date_to: date | None, limit: int, offset: int,
    ) -> SessionSearchResult:
        """Search archived message text within inclusive local calendar dates"""
        ...

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Query persisted usage statistics"""
        ...
