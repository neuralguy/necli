from copy import deepcopy

from necli.core.models.session import SessionSnapshot
from necli.core.ports.session import SessionRepository
from necli.core.ports.pricing import PricingCatalog
from necli.core.ports.tokens import TokenCounter
from necli.application.sessions.session import Session


def snapshot_session(*, session: Session) -> SessionSnapshot:
    """Capture one aggregate for persistence"""
    metadata = dict(vars(session))
    metadata.pop("messages")
    metadata.pop("id")
    metadata.pop("accounting")
    metadata.pop("token_counter")
    metadata.pop("_cost_cache")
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

    def create(self, *, working_dir: str = "") -> Session:
        """Create a new aggregate"""
        return Session(working_dir=working_dir, pricing=self.pricing, token_counter=self.token_counter)

    def load(self, *, session_id: str) -> Session | None:
        """Restore an aggregate"""
        snapshot = self.repository.load(session_id=session_id)

        if snapshot is None:
            return None

        return restore_session(snapshot=snapshot, pricing=self.pricing, token_counter=self.token_counter)

    def save(self, *, session: Session) -> None:
        """Persist an aggregate"""
        self.repository.save(snapshot=snapshot_session(session=session))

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
