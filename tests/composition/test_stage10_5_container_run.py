import asyncio
from pathlib import Path
from unittest.mock import Mock

from necli.application.agent.dependencies import RunToolServices
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.runtime import AgentRuntime
from necli.application.prompts.builder import PromptBuilder
from necli.bootstrap.container import ApplicationContainer
from necli.core.models.agent import UserRequest
from necli.core.models.messages import ModelMessage
from necli.core.models.streaming import Completed
from necli.core.models.tools import ToolCall
from tests.agent.test_agent_run_injection_and_lifecycle import Conversation, RecordingServices


def test_container_keeps_workspace_separate_from_saved_session(tmp_path) -> None:
    """Execute a composed run in the selected workspace while plans use session storage"""
    workspace = tmp_path / "workspace"
    session_dir = tmp_path / "saved-session"
    workspace.mkdir()
    services = RecordingServices()
    conversation = Conversation(
        scripts=[
            Completed(
                message=ModelMessage(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(command="finish", tool_name="finish", args={"text": "done"}),),
                )
            )
        ]
    )
    runtime = Mock(spec=AgentRuntime)
    runtime.background.consume_interruptions.return_value = []
    runtime.event_sink = services
    runtime.diagnostics = services
    session_service = Mock()
    session_service.location.return_value = session_dir
    container = ApplicationContainer(
        runtime=runtime,
        session_service=session_service,
        skill_repository=services,
        prompt_builder=Mock(spec=PromptBuilder),
        prompt_assembler_factory=Mock(return_value=services),
        run_tools=lambda **values: RunToolServices(catalog=services, executor=services),
        conversation_factory=Mock(return_value=conversation),
        hooks=services,
        token_counter=services,
        session_notes=services,
        file_state=services,
    )
    session = Mock()
    session.task_runs = []

    run = container.create_agent_run(
        provider_id="test",
        model_id="model",
        display_name="Model",
        working_directory=str(workspace),
        session=session,
        api_session=Mock(),
    )
    result = asyncio.run(run.execute(request=AgentRunRequest(request=UserRequest(text="hello"))))

    assert result.text == "contents"
    assert run.context.working_dir == workspace.as_posix()
    assert run.working_directory == workspace
    assert run.context.plan_service.repository.directory == session_dir
    assert session_service.location.call_args_list[0].kwargs == {"session": session, "create": True}


def test_container_builds_runs_with_isolated_caches() -> None:
    runtime = Mock(spec=AgentRuntime)
    runtime.event_sink = Mock()
    prompt_builder = Mock(spec=PromptBuilder)
    assembler_factory = Mock()
    tool_factory = Mock()
    container = ApplicationContainer(
        runtime=runtime,
        session_service=Mock(),
        skill_repository=Mock(),
        prompt_builder=prompt_builder,
        prompt_assembler_factory=assembler_factory,
        run_tools=tool_factory,
        conversation_factory=Mock(),
        hooks=Mock(),
        token_counter=Mock(),
        session_notes=Mock(),
        file_state=Mock(),
    )
    assembler_factory.return_value = Mock()

    first_run = container.create_agent_run(
        provider_id="test",
        model_id="model",
        display_name="Model",
        working_directory=Path.cwd().as_posix(),
    )
    second_run = container.create_agent_run(
        provider_id="test",
        model_id="model",
        display_name="Model",
        working_directory=Path.cwd().as_posix(),
    )

    assert first_run.context.result_cache is not second_run.context.result_cache
    assert assembler_factory.call_count == 2
