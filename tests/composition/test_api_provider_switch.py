import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from necli.application.conversation import ApiSession
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.model_invocation import ApplicationModelConversation, ApplicationModelGateway
from necli.bootstrap import terminal_root
from necli.core.models.background import BackgroundTaskNotification
from necli.core.models.messages import ModelMessage
from necli.core.models.permission import PermissionDecision
from necli.core.models.tools import ToolCall
from necli.core.models.request import ModelRequest
from necli.core.models.streaming import Completed
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.slash_handler import _handle_switch_api
from tests.application.test_model_transport import FakeProvider


def test_production_api_switch_restores_history_and_sends_next_request(monkeypatch, tmp_path):
    provider = FakeProvider()
    monkeypatch.setattr(provider, "refresh_credentials", lambda: None, raising=False)
    monkeypatch.setattr(provider, "_reset_api_credential_index", lambda: None, raising=False)
    transport_factory = terminal_root.ProviderModelGateway
    monkeypatch.setattr(
        terminal_root,
        "ProviderModelGateway",
        lambda **kwargs: transport_factory(
            provider_factory=lambda **options: provider,
            settings=kwargs["settings"],
            event_sink=kwargs.get("event_sink"),
        ),
    )
    monkeypatch.setattr(
        terminal_root, "bind_interactive_invocation", lambda **kwargs: kwargs["bootstrap"]
    )
    bootstrap = terminal_root.build_terminal_invocation()
    container = bootstrap.container
    assert isinstance(container.runtime.model_gateway, ApplicationModelGateway)
    session = container.session_service.create(working_dir=str(tmp_path))
    session.add_user_message(content="previous question")
    session.add_assistant_message(content="previous answer")
    run = container.create_agent_run(
        provider_id="old",
        model_id="old-model",
        display_name="Old model",
        working_directory=str(tmp_path),
        session=session,
        permission_policy=SimpleNamespace(
            decide=AsyncMock(return_value=PermissionDecision(allowed=True)),
        ),
        api_session=bootstrap.make_api_session(provider_id="old", model_id="old-model"),
    )
    runtime = FrontendRuntimeService(agent_run=run)
    state = SimpleNamespace(
        agent_run=run,
        frontend_runtime=runtime,
        session=session,
        frontend_services=SimpleNamespace(
            diagnostics=container.runtime.diagnostics,
            providers=SimpleNamespace(get_provider=lambda **kwargs: None),
        ),
    )

    async def check():
        try:
            await _handle_switch_api(
                act=SlashResult(switch_api="new", switch_api_model="new-model"),
                state=state,
            )
            assert isinstance(run.conversation, ApplicationModelConversation)
            assert isinstance(run.context.api_session, ApiSession)
            assert run.context.api_session is run.conversation.session
            assert (run.model.provider_id, run.model.model_id) == ("new", "new-model")
            assert state.cur_model == "new-model"
            assert run.session is session
            assert [message.content for message in run.context.api_session.messages] == [
                "previous question",
                "previous answer",
            ]
            result = await run.conversation.invoke(
                request=ModelRequest(
                    messages=(ModelMessage(role="user", content="next question"),),
                    system_prompt="",
                    stream=False,
                )
            )
            assert isinstance(result, Completed)
            assert result.message.content == "answer"
            assert [message.content for message in provider.calls[-1][0]] == [
                "previous question",
                "previous answer",
                "next question",
            ]
            assert run.context.api_session.request_count == 1
            previous = run.context.api_session
            await runtime.refresh_active_model()
            assert run.context.api_session is not previous
            assert run.context.api_session.messages == previous.messages
            assert run.context.api_session.request_count == 1

            for index in range(2):
                output = f"background output {index}\n" * 1000
                notification = BackgroundTaskNotification(
                    task_id=f"job-{index}",
                    source_tool_call_id=f"shell-{index}",
                    status="completed",
                    exit_code=0,
                    elapsed_seconds=1.0,
                    command="background command",
                    cwd=str(object=tmp_path),
                    output=output,
                )
                completed = await run.conversation.invoke(
                    request=ModelRequest(
                        messages=(),
                        system_prompt="",
                        background_notifications=(notification,),
                        result_cache=run.context.result_cache,
                        stream=False,
                    )
                )
                assert isinstance(completed, Completed)
                content = next(
                    message.content
                    for message in provider.calls[-1][0]
                    if f"<task-id>job-{index}</task-id>" in message.content
                )
                result_id = content.split("<output-ref>")[1].split("</output-ref>")[0]
                tools = run.run_tools(
                    context=run.context,
                    model=run.model,
                    interaction=None,
                    background=False,
                )
                expanded = await tools.executor.execute(
                    call=ToolCall(
                        id=f"expand-{index}",
                        tool_name="expand_tool_result",
                        command="expand_tool_result",
                        args={"id": result_id},
                    ),
                    working_directory=tmp_path,
                )
                assert expanded.status == "ok"
                assert expanded.output == output
                assert expanded.full_content is True
                assert output not in content
                await runtime.refresh_active_model()

        finally:
            await run.close()

    asyncio.run(check())
