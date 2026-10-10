from dataclasses import dataclass
from typing import Protocol

from necli.application.agent.context import AgentContext
from necli.core.models.agent import ModelSelection
from necli.core.ports.interaction import UserInteractionPort
from necli.core.ports.tools import ToolCatalog, ToolExecutor


@dataclass(frozen=True, slots=True, kw_only=True)
class RunToolServices:
    """Hold the descriptor catalog and executor for one turn"""

    catalog: ToolCatalog
    executor: ToolExecutor


class RunToolServicesFactory(Protocol):
    """Bind tool collaborators to current run state"""

    def __call__(
        self,
        *,
        context: AgentContext,
        model: ModelSelection,
        interaction: UserInteractionPort | None,
        background: bool,
    ) -> RunToolServices:
        """Create tool services for the current context and model"""
