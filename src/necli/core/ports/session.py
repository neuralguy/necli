from datetime import date
from pathlib import Path
from typing import Protocol

from necli.core.models.session import SessionSearchResult, SessionSnapshot, SubagentRunArchive
from necli.core.ports.session_notes import SessionNotesSource


class SessionRepository(Protocol):
    """Defines session snapshot persistence"""

    def load(self, session_id: str) -> SessionSnapshot | None:
        """Loads a snapshot by session identifier"""
        ...

    def history_size(self, *, session_id: str) -> int:
        """Estimate stored history bytes without loading message contents"""
        ...

    def save(self, *, snapshot: SessionSnapshot) -> SessionSnapshot | None:
        """Persists a snapshot"""
        ...

    def read_payload(self, *, session_id: str, key: str) -> dict:
        """Read one immutable archived payload without caching it"""
        ...

    def archive_payloads(self, *, session_id: str, payloads: tuple[dict, ...]) -> tuple[str, ...]:
        """Durably store immutable payloads and return their addresses in order"""
        ...

    def append_events(self, *, session_id: str, events: tuple[dict, ...]) -> int:
        """Durably append a nonempty batch and return its last journal position"""
        ...

    def append_subagent_run(self, *, session_id: str, run_id: str, completion: dict) -> SubagentRunArchive:
        """Publish a completed run's immutable details and final journal record"""
        ...

    def save_notes(self, *, session_id: str, session: SessionNotesSource) -> None:
        """Persist continuity notes from the active dialogue"""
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
