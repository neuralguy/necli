from typing import Protocol

from necli.application.agent.loop_kernel import ModelRequestPort
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.request import ModelRequest
from necli.core.ports.background import BackgroundManager
from necli.core.ports.hooks import HookPort


class ModelDelivery(Protocol):
    """Acquire model delivery without choosing lifecycle or continuation algorithms"""

    async def create(
        self,
        *,
        canonical_request: ModelRequest,
        request: AgentRunRequest,
        context,
        conversation,
        model: str,
        session,
    ) -> ModelRequestPort:
        """Acquire one model request adapter using current serialized run dependencies"""
        ...


class ContinuationFactory(Protocol):
    """Bind fresh per-turn kernel operations to the chosen model delivery"""

    def __call__(
        self,
        *,
        adapter: ModelRequestPort,
        context,
        conversation,
        execute_batch,
        hooks: HookPort,
        background: BackgroundManager,
    ):
        """Create fresh continuation, execution and recording state for one turn"""
        ...
