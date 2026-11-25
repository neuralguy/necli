import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from necli.core.models.agent import ModelSelection
from necli.interfaces.cli.commands import activity_display, slash_handler, turn_execution
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


def _settings(**values):
    return SimpleNamespace(
        get=lambda *, key, default=None: values.get(key, {"colors.error": "red"}.get(key, default))
    )


def test_activity_refresh_binds_projection_and_reports_previous_activity(monkeypatch):
    context, session = object(), object()
    projection = CliAgentProjection()
    state = SimpleNamespace(
        agent_run=SimpleNamespace(context=context),
        projection=projection,
        session=session,
        shell=None,
    )
    statuses = []
    monkeypatch.setattr(
        activity_display,
        "_set_activity_status",
        lambda *, state, status: statuses.append((state, status)),
    )
    activity_display._refresh_status(state=state)
    projection.refresh_activity(activity="working")
    activity_display._refresh_status(state=state)
    projection.refresh_activity(activity="waiting")
    assert projection.context is context and projection.session is session
    assert statuses == [(state, "working"), (state, "waiting")]


def test_status_keeps_pending_messages_visible_while_queue_is_waiting(monkeypatch):
    """Show the retained backlog even when no queue callback is running"""
    shell = Mock()
    queue = SimpleNamespace(
        current_kind=None,
        status_text=lambda: "2 queued",
        pending_message_texts=lambda: ["older", "newer"],
    )
    state = SimpleNamespace(
        shell=shell, agent_queue=queue, projection=CliAgentProjection(),
        agent_run=SimpleNamespace(context=object()), session=object(),
    )
    monkeypatch.setattr(
        target=activity_display, name="build_status_line", value=lambda *, state, extra: extra,
    )
    activity_display._refresh_status(state=state)
    shell.set_queued_messages.assert_called_once_with(messages=["older", "newer"])


def test_headless_reads_subagent_concurrency_from_application_settings():
    """Pass configured subagent concurrency and headless ports to the agent run"""
    from necli.application.permissions.policy import ConfiguredPermissionPolicy
    from necli.interfaces.headless.bootstrap import UnsupportedInteractionPort, create_headless_run

    calls = []

    def make_run(**kwargs):
        calls.append(kwargs)
        return object()

    services = SimpleNamespace(
        create_agent_run=make_run, settings=_settings(**{"subagent.max_concurrency": 5})
    )
    permissions = SimpleNamespace(get_decision=lambda **kwargs: None)
    selection = ModelSelection(provider_id="p", model_id="m", display_name="m")
    result = create_headless_run(
        services=services,
        selection=selection,
        event_sink=object(),
        permissions=permissions,
        workdir="/tmp",
    )
    assert result is not None
    assert len(calls) == 1
    assert calls[0]["subagent_max_concurrency"] == 5
    assert isinstance(calls[0]["permission_policy"], ConfiguredPermissionPolicy)
    assert isinstance(calls[0]["interaction_port"], UnsupportedInteractionPort)


def test_reflect_executes_request_with_state_projection(monkeypatch):
    from necli.application.agent.requests import AgentRunRequest

    received = []
    recorded = []
    session = SimpleNamespace(add_runtime_event=lambda *, content, model: recorded.append((content, model)))

    async def execute(*, request):
        received.append(request)
        return SimpleNamespace(text="done")

    diagnostics = SimpleNamespace(record=lambda **kwargs: None)
    run = SimpleNamespace(
        context=object(),
        execute=execute,
        runtime=SimpleNamespace(background=object(), diagnostics=diagnostics),
    )
    state = SimpleNamespace(
        msg_num=0,
        session=session,
        cur_model="model",
        agent_run=run,
        projection=CliAgentProjection(),
        workdir="/tmp",
        mode_state={"mode": "agent"},
        last_elapsed=0,
        frontend_services=SimpleNamespace(
            settings=_settings(), providers=object(), sessions=object(), diagnostics=diagnostics
        ),
        shell=None,
        interrupt_controller=object(),
        model_routes=SimpleNamespace(action_uses_helper=lambda **kwargs: False),
        telegram_interactions=None,
        telegram_bridge=object(),
    )

    async def interrupt(**kwargs):
        await kwargs["coroutine"]
        return 0, False

    monkeypatch.setattr(slash_handler, "_run_with_interrupt", interrupt)
    monkeypatch.setattr(slash_handler, "_print_response_separator", lambda **kwargs: None)
    asyncio.run(slash_handler._handle_reflect(state=state))
    assert len(received) == 1
    assert isinstance(received[0], AgentRunRequest)
    expected = f"[NECLI EVENT: reflect_task]\n{slash_handler.REFLECT_PROMPT.strip()}\n[END NECLI EVENT]"
    assert recorded == [(expected, "model")]
    assert received[0].request.text == expected
    assert received[0].event_sink.projection is state.projection
    assert received[0].file_delivery is state.telegram_bridge


def test_background_resume_connect_error_is_reported_and_closes_telegram_turn(monkeypatch):
    """Preserve the network failure and close Telegram without leaving a wait active"""
    diagnostics = []
    printed = []
    turn_endings = []
    error = httpx.ConnectError("provider unavailable")
    context = SimpleNamespace(
        waiting_for_background=True,
        has_running_subagents=lambda: False,
    )

    async def execute(*, request):
        return SimpleNamespace(text="unused")

    background = SimpleNamespace(
        clear_finish_event=lambda: None,
        drain=lambda: ["finished"],
        has_pending_finished=Mock(return_value=True),
    )
    run = SimpleNamespace(
        context=context,
        execute=execute,
        replace_session=lambda **kwargs: None,
        conversation=SimpleNamespace(session=None),
        runtime=SimpleNamespace(
            background=background,
            diagnostics=SimpleNamespace(
                record=lambda **kwargs: diagnostics.append(kwargs),
            ),
        ),
    )

    async def end_turn(**kwargs):
        turn_endings.append(kwargs)

    bridge = SimpleNamespace(
        is_running=True,
        begin_turn=lambda: None,
        end_turn=end_turn,
    )
    state = SimpleNamespace(
        agent_run=run,
        projection=CliAgentProjection(),
        session=SimpleNamespace(add_runtime_event=lambda **kwargs: None),
        cur_model="model",
        msg_num=0,
        mode_state={"mode": "agent"},
        last_elapsed=0,
        workdir="/tmp",
        telegram_bridge=bridge,
        telegram_events=lambda: object(),
        frontend_services=SimpleNamespace(
            settings=_settings(),
            sessions=object(),
            diagnostics=SimpleNamespace(
                record=lambda **kwargs: diagnostics.append(kwargs),
            ),
        ),
        shell=SimpleNamespace(print_block=lambda *, renderable: printed.append(str(renderable))),
        interrupt_controller=object(),
        background_resume_blocked=False,
    )

    monkeypatch.setattr(
        turn_execution, "partition_background_results", lambda **kwargs: ("notice", [])
    )
    monkeypatch.setattr(turn_execution, "create_run_presenter", lambda **kwargs: object())
    monkeypatch.setattr(turn_execution, "set_session_terminal_title", lambda **kwargs: None)
    monkeypatch.setattr(turn_execution, "_save_image_descriptions", lambda **kwargs: asyncio.sleep(0))
    monkeypatch.setattr(turn_execution, "_set_activity_status", lambda **kwargs: None)

    async def interrupt(**kwargs):
        await kwargs["coroutine"]
        raise error

    monkeypatch.setattr(turn_execution, "_run_with_interrupt", interrupt)
    assert asyncio.run(turn_execution._resume_agent_for_background(state=state)) is True

    assert diagnostics[0]["event_name"] == "terminal.resume_failed"
    assert diagnostics[0]["values"]["error"] == "provider unavailable"
    assert diagnostics[0]["values"]["error_type"] == "ConnectError"
    assert printed == ["Agent error: ConnectError: provider unavailable"]
    assert turn_endings == [{"waiting": False}]
    assert state.background_resume_blocked is True
    background.has_pending_finished.assert_not_called()


@pytest.mark.parametrize(("waiting", "expected_status"), [(True, "working"), (False, "done")])
def test_background_resume_binds_projection_session(monkeypatch, waiting, expected_status):
    """Retain the session and activity status through a background continuation"""
    projection = CliAgentProjection()
    session = SimpleNamespace(add_system_message=lambda **kwargs: None)
    context = SimpleNamespace(waiting_for_background=waiting, has_running_subagents=lambda: False)

    async def execute(*, request):
        return SimpleNamespace(text="ok")

    background = SimpleNamespace(
        clear_finish_event=lambda: None,
        drain=lambda: ["finished"],
        has_pending_finished=lambda: False,
    )
    run = SimpleNamespace(
        context=context,
        execute=execute,
        replace_session=lambda **kwargs: None,
        conversation=SimpleNamespace(session=None),
        runtime=SimpleNamespace(background=background, diagnostics=SimpleNamespace()),
    )
    state = SimpleNamespace(
        agent_run=run,
        projection=projection,
        session=session,
        cur_model="model",
        msg_num=0,
        mode_state={"mode": "agent"},
        last_elapsed=0,
        workdir="/tmp",
        telegram_bridge=None,
        frontend_services=SimpleNamespace(settings=_settings(), sessions=object()),
        shell=None,
        interrupt_controller=object(),
        background_resume_blocked=False,
    )
    monkeypatch.setattr(
        turn_execution, "partition_background_results", lambda **kwargs: ("notice", [])
    )
    activity = Mock()
    monkeypatch.setattr(turn_execution, "_set_activity_status", activity)
    notifications = []
    monkeypatch.setattr(
        turn_execution, "_notify_turn_done", lambda **kwargs: notifications.append(kwargs)
    )
    monkeypatch.setattr(
        turn_execution, "_evaluate_completed_mentor", lambda **kwargs: asyncio.sleep(0)
    )
    monkeypatch.setattr(turn_execution, "set_session_terminal_title", lambda **kwargs: None)

    async def interrupt(**kwargs):
        await kwargs["coroutine"]
        return 80, False

    monkeypatch.setattr(turn_execution, "_run_with_interrupt", interrupt)
    assert asyncio.run(turn_execution._resume_agent_for_background(state=state)) is True
    assert projection.session is session and projection.context is context
    assert notifications == []
    activity.assert_called_with(state=state, status=expected_status)
