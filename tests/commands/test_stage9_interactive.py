import asyncio
from types import SimpleNamespace

from necli.bootstrap.interactive_bootstrap import bind_frontend_runtime
from necli.core.models.agent import ModelSelection
from necli.core.models.mode import AgentMode
from necli.interfaces.cli.commands.terminal_input import InteractiveAdapter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.submissions import (
    SUBMIT_BG_RESUME,
    SUBMIT_EOF,
    SUBMIT_INTERRUPT,
    SUBMIT_SLASH,
    SUBMIT_TG,
    SUBMIT_USER,
)


def test_adapter_routes_terminal_telegram_and_commands():
    """Route accepted submissions through the serial queue"""
    calls = []
    submissions = asyncio.Queue()
    queue = SimpleNamespace(
        pending=[],
        submit_user=lambda *, text: calls.append(("user", text)),
        submit_telegram=lambda *, text: calls.append(("telegram", text)),
        submit_slash=lambda *, text: calls.append(("slash", text)),
    )

    async def immediate(*, text):
        """Record an immediate terminal command"""
        calls.append(("immediate", text))

    async def scenario():
        """Route submissions and join immediate command tasks"""
        adapter = InteractiveAdapter(
            shell=SimpleNamespace(submissions=submissions),
            queue=queue,
            background_command="resume",
            run_immediate=immediate,
            interrupt=lambda: calls.append(("interrupt", "")),
            mirror_user=lambda *, text: calls.append(("mirror", text)),
            mark_working=lambda: None,
            on_task_done=lambda task: task.result(),
            refresh_appearance=lambda: calls.append(("refresh", "")),
        )

        for submission in (
            (SUBMIT_USER, "hello"),
            (SUBMIT_TG, "remote"),
            (SUBMIT_SLASH, "/new"),
            (SUBMIT_SLASH, "/help"),
            (SUBMIT_SLASH, " "),
            (SUBMIT_BG_RESUME, None),
            (SUBMIT_INTERRUPT, None),
            (SUBMIT_EOF, None),
        ):
            submissions.put_nowait(item=submission)

        await adapter.run()
        await asyncio.gather(*adapter.immediate_tasks)

    asyncio.run(main=scenario())
    assert calls == [
        ("refresh", ""),
        ("mirror", "hello"),
        ("user", "hello"),
        ("refresh", ""),
        ("telegram", "remote"),
        ("refresh", ""),
        ("slash", "/new"),
        ("refresh", ""),
        ("refresh", ""),
        ("slash", "resume"),
        ("interrupt", ""),
        ("immediate", "/help"),
    ]


def test_tools_command_executes_during_active_agent_turn():
    """Run tool configuration immediately instead of joining the pending turn queue"""
    calls = []
    submissions = asyncio.Queue()
    queue = SimpleNamespace(
        busy=True,
        pending=[SimpleNamespace(text="waiting user message")],
        submit_slash=lambda *, text: calls.append(("queued", text)),
    )

    async def immediate(*, text):
        """Record the direct command execution"""
        calls.append(("immediate", text))

    async def scenario():
        """Submit tool management while the agent queue remains occupied"""
        adapter = InteractiveAdapter(
            shell=SimpleNamespace(submissions=submissions),
            queue=queue,
            background_command="resume",
            run_immediate=immediate,
            interrupt=lambda: None,
            mirror_user=lambda *, text: None,
            mark_working=lambda: None,
            on_task_done=lambda task: task.result(),
            refresh_appearance=lambda: None,
        )
        submissions.put_nowait((SUBMIT_SLASH, "/tools"))
        submissions.put_nowait((SUBMIT_EOF, None))
        await adapter.run()
        await asyncio.gather(*adapter.immediate_tasks)

    asyncio.run(main=scenario())
    assert calls == [("immediate", "/tools")]
    assert [item.text for item in queue.pending] == ["waiting user message"]


def test_bootstrap_mode_callback_updates_prompt_and_mode_state():
    """Refresh terminal fields after shared runtime changes"""
    session = SimpleNamespace(message_count=4)
    saved = []
    run = SimpleNamespace(
        session_service=SimpleNamespace(save=lambda *, session: saved.append(session)),
        session=session,
        model=ModelSelection(provider_id="p", model_id="m", display_name="Model"),
        mode=AgentMode.AGENT,
        context=SimpleNamespace(mode="agent"),
    )
    state = SimpleNamespace(
        agent_run=run,
        session=session,
        prompt_input=SimpleNamespace(mode="agent"),
        mode_state={"mode": "agent", "changed": False},
        cur_model="Old",
        msg_num=0,
        projection=CliAgentProjection(),
    )

    class StubContainer:
        def frontend_services(self, **kwargs):
            def change_mode(*, mode):
                run.context.mode = mode
                kwargs["on_mode_changed"](mode=mode)

            return SimpleNamespace(
                runtime=SimpleNamespace(set_mode=change_mode), sessions=run.session_service
            )

    bootstrap = SimpleNamespace(
        container=StubContainer(),
        providers=object(),
        tools=object(),
        integrations=object(),
        settings=object(),
        permissions=object(),
        invalidate_model_callback=lambda: None,
        recap_generator=lambda **kwargs: None,
        compression_generator=lambda **kwargs: None,
    )
    runtime = bind_frontend_runtime(state=state, bootstrap=bootstrap)
    runtime.set_mode(mode="planning")
    assert run.context.mode == "planning"
    assert state.prompt_input.mode == "planning"
    assert state.mode_state == {"mode": "planning", "changed": False}


def test_bootstrap_binds_persistence_callback_to_current_projection():
    """A subagent projection must persist via its own frontend service."""
    saved = []
    session = SimpleNamespace(message_count=0)
    service = SimpleNamespace(save=lambda *, session: saved.append(session))
    runtime = SimpleNamespace()
    state = SimpleNamespace(
        agent_run=SimpleNamespace(),
        session=session,
        prompt_input=None,
        mode_state={"mode": "agent"},
        projection=CliAgentProjection(),
    )
    container = SimpleNamespace(
        frontend_services=lambda **kwargs: SimpleNamespace(runtime=runtime, sessions=service)
    )
    bootstrap = SimpleNamespace(
        container=container,
        providers=None,
        tools=None,
        integrations=None,
        settings=None,
        permissions=object(),
        invalidate_model_callback=lambda: None,
        recap_generator=lambda **kwargs: None,
        compression_generator=lambda **kwargs: None,
    )
    bind_frontend_runtime(state=state, bootstrap=bootstrap)
    state.projection.save_session(session=session)
    assert saved == [session]
