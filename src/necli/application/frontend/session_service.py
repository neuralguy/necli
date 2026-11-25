from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from necli.application.history_mapper import restore_api_session_history
from necli.application.sessions.compression import CompressionService
from necli.application.sessions.service import SessionService
from necli.application.sessions.session import Session
from necli.core.models.agent_events import HistoryArchived, PlanUpdated
from necli.core.models.provider_messages import BaseMessage

if TYPE_CHECKING:
    from necli.application.frontend.contracts import FrontendAgentRun


class FrontendSessionService:
    """Coordinate session changes and compression for one run"""

    def __init__(self, *, session_service: SessionService, compression_service: Callable[..., CompressionService] = CompressionService, invalidate_model_callback: Callable[[], None] | None = None):
        """Store persistence and compression services"""
        self.session_service = session_service
        self.compression_service = compression_service
        self.invalidate_model_callback = invalidate_model_callback

    def create(self, *, working_dir: str = "") -> Session:
        """Delegate aggregate creation to the persistence service"""
        return self.session_service.create(working_dir=working_dir)

    def load(self, *, session_id: str) -> Session | None:
        """Delegate aggregate loading to the persistence service"""
        return self.session_service.load(session_id=session_id)

    def history_size(self, *, session_id: str) -> int:
        """Estimate persisted history bytes before loading a conversation"""
        return self.session_service.history_size(session_id=session_id)

    def save(self, *, session: Session) -> None:
        """Delegate aggregate persistence to the persistence service"""
        self.session_service.save(session=session)

    def rename(self, *, session: Session, user_text: str) -> None:
        """Delegate session identity changes to the persistence service"""
        self.session_service.rename(session=session, user_text=user_text)

    def delete(self, *, session_id: str) -> None:
        """Delete a saved session through the persistence service"""
        self.session_service.delete(session_id=session_id)

    def location(self, *, session: Session, create: bool = False):
        """Delegate repository location resolution to the persistence service"""
        return self.session_service.location(session=session, create=create)

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """Delegate persisted summary queries to the persistence service"""
        return self.session_service.list_sessions(limit=limit, fast=fast)

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Delegate usage queries to the persistence service"""
        return self.session_service.get_statistics(days=days)

    async def new_chat(self, *, agent_run: FrontendAgentRun, working_dir: str = "") -> Session:
        """Create and activate a new session"""
        session = self.session_service.create(working_dir=working_dir)
        self.session_service.save(session=session)
        await self._activate(agent_run=agent_run, session=session)
        return session

    async def switch_session(self, *, agent_run: FrontendAgentRun, session_id: str) -> Session:
        """Load and activate a saved session"""
        session = self.session_service.load(session_id=session_id)

        if session is None:
            raise ValueError(f"Session not found: {session_id}")

        await self._activate(agent_run=agent_run, session=session)
        return session

    async def branch(self, *, agent_run: FrontendAgentRun, session: Session) -> Session:
        """Create a new session containing a copy of the supplied history"""
        branch = self.session_service.create(working_dir=session.working_dir)
        branch.copy_history_from(source=session)
        first_user = next((message.content for message in session.messages if message.role == "user"), "")

        if first_user:
            self.session_service.rename(session=branch, user_text=first_user)

        self.session_service.save(session=branch)
        await self._activate(agent_run=agent_run, session=branch)
        return branch

    async def compress(self, *, agent_run: FrontendAgentRun, session: Session, compressed_text: str, model: str = "", tail_index: int | None = None, pending_messages: tuple[BaseMessage, ...] = ()) -> Session:
        """Record a full or partial compression and restore conversation history"""
        plan = agent_run.context.plan

        if plan is None and agent_run.context.plan_service is not None:
            plan = agent_run.context.plan_service.load()

        if plan is not None and not plan.is_complete:
            lines = [compressed_text, "", "[Active plan]", f"Goal: {plan.goal}"]

            for index, step in enumerate(plan.steps, start=1):
                lines.append(f"{index}. [{step.status.value}] {step.title}")

            compressed_text = "\n".join(lines)

        compression = self.compression_service(session=session)
        previous = {name: getattr(session, name) for name in ("compression_error", "_cost_cache", "last_provider_input", "updated_at")}
        previous_compressions = list(session.compressions)
        previous_messages = session.messages
        conversation = agent_run.conversation

        try:
            if tail_index is None:
                compression.compress_reset(compressed_text=compressed_text, model=model)
            else:
                compression.compress_reset_partial(compressed_text=compressed_text, tail_index=tail_index, model=model)

            self.session_service.save(session=session)

            if self.invalidate_model_callback is not None:
                self.invalidate_model_callback()

            conversation.reset()
            restore_api_session_history(session=session, api_session=conversation.session)
            conversation.session.messages.extend(pending_messages)
        except Exception:
            session.compressions = previous_compressions
            session.messages = previous_messages

            for name, value in previous.items():
                setattr(session, name, value)

            self.session_service.save(session=session)

            conversation.reset()
            restore_api_session_history(session=session, api_session=conversation.session)
            conversation.session.messages.extend(pending_messages)

            raise

        event_handler = getattr(agent_run.context, "event_handler", None)

        if event_handler is not None:
            event_handler.emit(event=HistoryArchived(session=session))

        if plan is not None and not plan.is_complete:
            agent_run.context.event_handler.emit(event=PlanUpdated(plan=plan))

        return session

    def recap(self, *, session: Session) -> str:
        """Build a recap transcript from active conversation history"""
        return self.compression_service(session=session).build_compress_text()

    async def _activate(self, *, agent_run: FrontendAgentRun, session: Session) -> None:
        """Replace run session and restore its model conversation history"""
        agent_run.replace_session(session=session)
        agent_run.conversation.reset()

        restore_api_session_history(session=session, api_session=agent_run.conversation.session)
