import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.application.prompts.runtime_events import format_runtime_event
from necli.interfaces.cli.commands import slash_handler
from necli.interfaces.cli.commands.definitions.session import reflect


@pytest.mark.parametrize("message_count, expected", [(0, False), (1, True)])
def test_reflect_requires_session_history(message_count, expected):
    """Request reflection only for a session with conversation history"""
    context = SimpleNamespace(session=SimpleNamespace(message_count=message_count))

    result = asyncio.run(reflect(context=context))

    assert result.do_reflect is expected


@pytest.mark.parametrize("use_helper", [False, True])
@pytest.mark.parametrize("has_shell", [False, True])
def test_reflect_prints_full_prompt_before_model_execution(monkeypatch, use_helper, has_shell):
    """Print the unmodified prompt once before either reflection model executes"""
    output = []
    received = []

    def print_static(*, renderable):
        """Capture the exact text sent to terminal scrollback"""
        output.append(renderable.plain)

    async def execute(*, request):
        """Check that scrollback contains the prompt before the request runs"""
        assert output == [slash_handler.REFLECT_PROMPT]
        received.append(request.request.text)

    async def interrupt(*, coroutine, **kwargs):
        """Execute the request without interactive interrupt handling"""
        await coroutine
        return 0, False

    run = SimpleNamespace(
        context=object(),
        model=SimpleNamespace(provider_id="provider", model_id="model"),
        runtime=SimpleNamespace(diagnostics=Mock()),
        conversation=SimpleNamespace(activate=nullcontext, session=object()),
        execute=execute,
        close=AsyncMock(),
    )
    shell = None

    if has_shell:
        shell = SimpleNamespace(print_static=print_static)

    state = SimpleNamespace(
        msg_num=0,
        session=SimpleNamespace(add_runtime_event=Mock()),
        cur_model="model",
        agent_run=run,
        shell=shell,
        projection=object(),
        model_routes=SimpleNamespace(
            action_uses_helper=lambda **kwargs: use_helper,
            effective_action_route=lambda **kwargs: run.model,
        ),
        make_api_session=lambda **kwargs: object(),
        frontend_services=SimpleNamespace(
            create_agent_run=lambda **kwargs: run,
            settings=SimpleNamespace(get=lambda **kwargs: kwargs["default"]),
            sessions=object(),
            diagnostics=SimpleNamespace(record=Mock()),
        ),
        workdir="/tmp",
        mode_state={"mode": "agent"},
        permission_policy=object(),
        interaction_port=object(),
        interrupt_controller=object(),
        telegram_interactions=None,
        telegram_bridge=None,
    )
    console = SimpleNamespace(print=lambda renderable: print_static(renderable=renderable))
    monkeypatch.setattr(target=slash_handler, name="Console", value=lambda: console)
    monkeypatch.setattr(target=slash_handler, name="create_run_presenter", value=lambda **kwargs: object())
    monkeypatch.setattr(target=slash_handler, name="restore_api_session_history", value=lambda **kwargs: None)
    monkeypatch.setattr(target=slash_handler, name="_run_with_interrupt", value=interrupt)
    monkeypatch.setattr(target=slash_handler, name="_print_response_separator", value=lambda **kwargs: None)

    asyncio.run(main=slash_handler._handle_reflect(state=state))

    assert output == [slash_handler.REFLECT_PROMPT]
    assert received == [format_runtime_event(kind="reflect_task", content=slash_handler.REFLECT_PROMPT)]
    state.session.add_runtime_event.assert_called_once_with(content=received[0], model="model")
