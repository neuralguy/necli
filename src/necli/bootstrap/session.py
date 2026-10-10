from functools import partial
from pathlib import Path

from necli.application.sessions.service import SessionService, restore_session, snapshot_session
from necli.application.sessions.session import Session, iter_assistant_usage
from necli.core.ports.pricing import PricingCatalog
from necli.core.ports.tokens import TokenCounter
from necli.infrastructure.persistence.sessions import JsonSessionRepository


def create_session_service(
    *, root: Path, pricing: PricingCatalog, token_counter: TokenCounter
) -> SessionService:
    """Build the session boundary for the supplied repository root and collaborators"""
    repository = JsonSessionRepository(
        root=root,
        session_factory=partial(Session, pricing=pricing, token_counter=token_counter),
        snapshot_factory=snapshot_session,
        aggregate_factory=partial(restore_session, pricing=pricing, token_counter=token_counter),
        usage_iterator=iter_assistant_usage,
        token_counter=token_counter,
    )
    return SessionService(repository=repository, pricing=pricing, token_counter=token_counter)
