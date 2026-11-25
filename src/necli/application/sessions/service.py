from copy import deepcopy
from threading import RLock

from necli.application.sessions.session import Session
from necli.core.models.archive import ArchiveReference
from necli.core.models.session import ArchivedMessage, Message, SessionSnapshot
from necli.core.ports.pricing import PricingCatalog
from necli.core.ports.session import SessionRepository
from necli.core.ports.tokens import TokenCounter


def snapshot_session(*, session: Session) -> SessionSnapshot:
    """Capture one aggregate for persistence"""
    metadata = dict(vars(session))
    metadata.pop("messages")
    metadata.pop("id")
    metadata.pop("accounting")
    metadata.pop("token_counter")
    metadata.pop("_cost_cache")
    metadata.pop("on_message")
    metadata.pop("archive_payload")
    return SessionSnapshot(session_id=session.id, messages=tuple(deepcopy(x=session.messages)), metadata=deepcopy(x=metadata))


def restore_session(*, snapshot: SessionSnapshot, pricing: PricingCatalog, token_counter: TokenCounter) -> Session:
    """Restore aggregate state from a snapshot"""
    session = Session(session_id=snapshot.session_id, pricing=pricing, token_counter=token_counter)
    vars(session).update(deepcopy(x=snapshot.metadata))
    session.id = snapshot.session_id
    session.messages = list(deepcopy(x=snapshot.messages))
    session._cost_cache = None
    return session


class SessionService:
    """Own aggregate persistence and repository locations"""

    def __init__(self, *, repository: SessionRepository, pricing: PricingCatalog, token_counter: TokenCounter):
        """Store repository, pricing, and token-counting dependencies"""
        self.repository = repository
        self.pricing = pricing
        self.token_counter = token_counter
        self._lock = RLock()

    def create(self, *, working_dir: str = "") -> Session:
        """Create a new aggregate"""
        session = Session(working_dir=working_dir, pricing=self.pricing, token_counter=self.token_counter)
        self.track(session=session)
        return session

    def load(self, *, session_id: str) -> Session | None:
        """Restore an aggregate"""
        snapshot = self.repository.load(session_id=session_id)

        if snapshot is None:
            return None

        session = restore_session(snapshot=snapshot, pricing=self.pricing, token_counter=self.token_counter)
        session.on_message = self.record_message
        session.archive_payload = lambda *, payload: self.archive_payload(session=session, payload=payload)
        return session

    def history_size(self, *, session_id: str) -> int:
        """Estimate persisted history bytes without restoring an aggregate"""
        return self.repository.history_size(session_id=session_id)

    def track(self, *, session: Session) -> None:
        """Attach incremental persistence to the current aggregate"""
        if session.on_message == self.record_message:
            return

        if session.messages:
            self.save(session=session)

        session.on_message = self.record_message
        session.archive_payload = lambda *, payload: self.archive_payload(session=session, payload=payload)

    def append_event(self, *, session: Session, event: dict) -> None:
        """Serialize incremental writes with full snapshot persistence"""
        with self._lock:
            self.repository.append_event(session_id=session.id, event=event)

    def record_message(self, *, session: Session, message: Message) -> None:
        """Persist a newly appended message before returning to its producer"""
        self.append_event(session=session, event={
            "kind": "message",
            "message": message.to_dict(),
            "metadata": {"id": session.id, "title": session.title, "working_dir": session.working_dir,
                         "created_at": session.created_at, "updated_at": session.updated_at,
                         "last_provider_input": session.last_provider_input},
        })

    def save(self, *, session: Session) -> None:
        """Persist an aggregate and compact its incremental messages"""
        with self._lock:
            persisted = self.repository.save(snapshot=snapshot_session(session=session))

            if isinstance(persisted, SessionSnapshot):
                messages = []

                for original, saved in zip(session.messages, persisted.messages, strict=True):
                    if isinstance(saved, ArchivedMessage):
                        messages.append(saved)
                    else:
                        messages.append(original)

                session.messages = messages
                session.subagent_runs = persisted.metadata["subagent_runs"]
                session.subagent_activity = persisted.metadata["subagent_activity"]
                session.task_runs = persisted.metadata["task_runs"]

    def archive_payload(self, *, session: Session, payload: dict) -> ArchiveReference:
        """Commit an immutable detail payload through the repository boundary"""
        with self._lock:
            key = self.repository.archive_payload(session_id=session.id, payload=payload)
            return ArchiveReference(session_id=session.id, key=key, read=self.repository.read_payload)

    def rename(self, *, session: Session, user_text: str) -> None:
        """Rename a new session through repository-owned identity"""
        session.id = self.repository.rename(session_id=session.id, user_text=user_text)

    def delete(self, *, session_id: str) -> None:
        """Delete a saved session"""
        self.repository.delete(session_id=session_id)

    def location(self, *, session: Session, create: bool = False):
        """Return the repository-owned location"""
        return self.repository.location(session_id=session.id, create=create)

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """Query persisted summaries"""
        return self.repository.list_sessions(limit=limit, fast=fast)

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Query usage statistics"""
        return self.repository.get_statistics(days=days)
