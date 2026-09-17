"""Compose runtime services and run-scoped application objects

Functions:
    create_runtime: Creates the shared services required by an application runtime
    create_agent_run: Creates one run with its model selection and optional conversation
"""

from pathlib import Path

from agent.conversation import ModelConversation, ProviderModelGateway
from agent.events import NullEventSink
from agent.models import AgentMode, ModelSelection
from agent.runner import AgentRun
from agent.runtime import AgentRuntime
from apis.agent_adapter import ApiSession
from session.session import Session
from tools.runtime.background import BackgroundSupervisor


def create_runtime(*, event_sink: object | None = None) -> AgentRuntime:
    """Create the shared services required by an application runtime"""
    if event_sink is None:
        event_sink = NullEventSink()

    return AgentRuntime(
        model_gateway=ProviderModelGateway(),
        background_supervisor=BackgroundSupervisor(),
        event_sink=event_sink,
    )


def create_agent_run(
    *,
    provider_id: str,
    model_id: str,
    display_name: str,
    working_directory: str,
    mode: str = "agent",
    session: Session | None = None,
    api_session: ApiSession | None = None,
    event_sink: object | None = None,
) -> AgentRun:
    """Create one run with its model selection and optional conversation"""
    conversation: ModelConversation | None = None

    if api_session is not None:
        conversation = ModelConversation(session=api_session)

    return AgentRun(
        runtime=create_runtime(event_sink=event_sink),
        model=ModelSelection(
            provider_id=provider_id,
            model_id=model_id,
            display_name=display_name,
        ),
        working_directory=Path(working_directory),
        mode=AgentMode(value=mode),
        session=session,
        conversation=conversation,
        event_sink=event_sink,
    )
