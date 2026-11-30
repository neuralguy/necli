from __future__ import annotations

from asyncio import Lock
from pathlib import Path
from typing import Protocol

from necli.application.agent.context import AgentContext
from necli.application.agent.main_policies import ContinuationFactory, ModelDelivery
from necli.application.agent.requests import AgentRunRequest
from necli.application.conversation import ApiSession
from necli.application.sessions.session import Session
from necli.core.models.agent import ModelSelection, TurnResult
from necli.core.models.mode import AgentMode
from necli.core.ports.events import EventSink
from necli.core.ports.interaction import UserInteractionPort
from necli.core.ports.model import ModelConversation, ModelGateway
from necli.core.ports.permission import PermissionPolicy


class WorkingRoundCallback(Protocol):
    """Publish the beginning or continuation of a working round"""

    def __call__(self, *, ctx: AgentContext, model: str, background_resume: bool) -> None:
        """Receive current context and round facts"""


class ModelChangedCallback(Protocol):
    """Receive an activated model display label"""

    def __call__(self, *, model_label: str) -> None:
        """Receive the selected model label"""


class ModeChangedCallback(Protocol):
    """Receive an activated mode"""

    def __call__(self, *, mode: str) -> None:
        """Receive the selected mode"""


class FrontendRunRuntime(Protocol):
    """Expose the model gateway used for model activation"""

    model_gateway: ModelGateway


class FrontendAgentRun(Protocol):
    """Expose run state and lifecycle used by frontend workflows"""

    context: AgentContext
    conversation: ModelConversation
    model: ModelSelection
    mode: AgentMode
    working_directory: Path
    session: Session | None
    runtime: FrontendRunRuntime
    turn_lock: Lock

    async def execute(self, *, request: AgentRunRequest) -> TurnResult:
        """Execute one typed frontend request"""

    def replace_conversation(self, *, conversation: ModelConversation) -> None:
        """Replace the current conversation"""

    def replace_session(self, *, session: Session) -> None:
        """Replace the current persisted session"""

    async def close(self) -> None:
        """Close the run-owned resources"""


class AgentRunFactory(Protocol):
    """Create runs with infrastructure collaborators already bound"""

    def __call__(
        self,
        *,
        provider_id: str,
        model_id: str,
        display_name: str,
        working_directory: str,
        mode: str = "agent",
        session: Session | None = None,
        api_session: ApiSession | None = None,
        event_sink: EventSink | None = None,
        permission_policy: PermissionPolicy | None = None,
        subagent_max_concurrency: int = 30,
        interaction_port: UserInteractionPort | None = None,
        delivery: ModelDelivery | None = None,
        continuation: ContinuationFactory | None = None,
        working_round: WorkingRoundCallback | None = None,
        background: bool = False,
    ) -> FrontendAgentRun:
        """Create a run from frontend-owned selection and interaction choices"""


