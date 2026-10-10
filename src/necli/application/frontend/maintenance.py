from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.compression import CompressionService
from necli.application.sessions.session import Session

if TYPE_CHECKING:
    from necli.application.frontend.contracts import FrontendAgentRun


class FrontendMaintenanceService:
    """Generate recaps and compress explicit session history"""

    def __init__(
        self,
        *,
        session_service: FrontendSessionService,
        recap_generator: Callable[..., Awaitable[str]],
        compression_generator: Callable[..., Awaitable[tuple[str, str]]],
        compression_prompt: str,
        compression_service: Callable[..., CompressionService] = CompressionService,
    ):
        """Store the persistence, generation, and compression dependencies"""
        self.session_service = session_service
        self.recap_generator = recap_generator
        self.compression_generator = compression_generator
        self.compression_prompt = compression_prompt
        self.compression_service = compression_service

    def recap_source(self, *, session: Session) -> str:
        """Build recap source text from the supplied session"""
        return self.compression_service(session=session).build_compress_text()

    async def generate_recap(self, *, conversation_text: str) -> str:
        """Generate a recap for explicit conversation text"""
        return await self.recap_generator(conversation_text=conversation_text)

    def compression_source(self, *, session: Session, tail_index: int) -> str:
        """Build compression source through the requested history boundary"""
        return self.compression_service(session=session).build_compress_text(upto_index=tail_index)

    async def generate_compression(
        self, *, history_text: str, action: str = "autoprune"
    ) -> tuple[str, str]:
        """Generate a compressed summary for explicit history text"""
        return await self.compression_generator(
            compress_prompt=f"{self.compression_prompt}\n\n{history_text}",
            action=action,
        )

    def source_is_current(
        self, *, session: Session, session_id: str, tail_index: int, history_text: str
    ) -> bool:
        """Report whether the captured source still matches the supplied session"""
        return (
            session.id == session_id
            and tail_index > 0
            and len(session.messages) >= tail_index
            and self.compression_source(session=session, tail_index=tail_index) == history_text
        )

    async def commit_compression(
        self,
        *,
        agent_run: FrontendAgentRun,
        session: Session,
        compressed_text: str,
        tail_index: int,
        model: str,
    ) -> Session:
        """Commit a compressed summary through the shared session workflow"""
        return await self.session_service.compress(
            agent_run=agent_run,
            session=session,
            compressed_text=compressed_text,
            tail_index=tail_index,
            model=model,
        )
