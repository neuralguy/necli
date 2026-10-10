import asyncio
from dataclasses import dataclass
from typing import Protocol

from necli.application.agent.loop_kernel import (
    LoopOutcome,
    ModelToolLoop,
    RunBudget,
    RunProfile,
    ToolCatalogView,
)
from necli.application.agent.requests import AgentRunRequest
from necli.core.models.agent import TurnResult


@dataclass(frozen=True)
class PreparedAgentTurn:
    """Hold the contracts required to run one prepared agent turn"""

    profile: RunProfile
    catalog: ToolCatalogView
    budget: RunBudget


class AgentEngineServices(Protocol):
    """Supply lifecycle operations without owning model iteration"""

    async def prepare(self, *, request: AgentRunRequest) -> PreparedAgentTurn | TurnResult:
        """Prepare request state and return the shared-loop contracts"""
        ...

    def finish(self, *, request: AgentRunRequest, outcome: LoopOutcome) -> TurnResult:
        """Finalize lifecycle state and return its public result"""
        ...

    def cancel(self) -> TurnResult:
        """Close interrupted model calls and preserve partial recording"""
        ...


class AgentEngineServicesFactory(Protocol):
    """Resolve services without exposing concrete lifecycle adapters to the engine"""

    def __call__(self, *, request: AgentRunRequest) -> AgentEngineServices:
        """Return lifecycle services for the current serialized request"""
        ...


@dataclass
class AgentEngine:
    """Run a prepared turn with the shared model/tool iteration owner"""

    loop: ModelToolLoop
    services: AgentEngineServices | AgentEngineServicesFactory

    async def execute(self, *, request: AgentRunRequest) -> TurnResult:
        """Prepare, run, and finalize one request"""
        if callable(self.services):
            services = self.services(request=request)
        else:
            services = self.services

        prepared = await services.prepare(request=request)

        if isinstance(prepared, TurnResult):
            return prepared

        try:
            outcome = await self.loop.run(
                profile=prepared.profile, catalog=prepared.catalog, budget=prepared.budget
            )
        except asyncio.CancelledError:
            return services.cancel()

        return services.finish(request=request, outcome=outcome)
