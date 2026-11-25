import asyncio
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.interfaces.cli.commands import helpers
from necli.interfaces.shared.localization import Localization


class Diagnostics:
    def __init__(self):
        self.events = []

    def record(self, **event):
        self.events.append(event)


class Settings:
    def __init__(self, language):
        self.language = language

    def get(self, *, key, default=None):
        return self.language if key == "language" else default


class Shell:
    def __init__(self):
        self.messages = []
        self.invalidations = 0
        self.blank_rows = 0

    def print_static(self, *, renderable):
        self.messages.append(renderable)

    def ensure_static_blank(self):
        self.blank_rows += 1

    def invalidate(self):
        self.invalidations += 1


def render_welcome(language, api):
    """Render a welcome panel for one language and provider"""
    output = StringIO()
    session = SimpleNamespace(message_count=0, id="session-id")
    sessions = SimpleNamespace(list_sessions=lambda **kw: [])
    panel = helpers._build_welcome_panel(
        model="test-model",
        session=session,
        workdir="/tmp/workspace",
        sessions=sessions,
        localize=Localization(settings=Settings(language)).t,
        active_api=api,
        colors=lambda *, role: "#ffffff",
        diagnostics=Diagnostics(),
    )
    Console(file=output, width=88, color_system=None).print(panel)
    return output.getvalue()


def test_welcome_provider_is_isolated_between_runs(bound_ui_settings):
    """Keep provider identity and localization specific to each render"""
    english = render_welcome("en", "provider-one")
    russian = render_welcome("ru", "provider-two")
    assert "provider-one" in english and "provider-two" not in english
    assert "provider-two" in russian and "provider-one" not in russian
    assert "Recent sessions" in english and "Недавние сессии" not in english
    assert "Недавние сессии" in russian and "Recent sessions" not in russian


def test_static_notice_and_separator_do_not_use_active_shell_locator():
    first, second = Shell(), Shell()
    helpers._notice("first", shell=first)
    helpers._notice("second", shell=second)
    helpers._print_response_separator(shell=first)
    assert first.messages == ["first"] and second.messages == ["second"]
    assert first.blank_rows == 1 and second.blank_rows == 0


def test_interrupt_redraw_only_invalidates_explicit_run_and_unbinds_on_end():
    first, second = Shell(), Shell()
    controller = helpers.InterruptController()
    context = SimpleNamespace(interrupted=False, interrupt_level=0)
    active_task = SimpleNamespace(done=lambda: False)
    controller.begin(task=active_task, context=context, invalidate=first.invalidate)
    assert controller.escalate() == 1
    assert (first.invalidations, second.invalidations) == (1, 0)
    assert context.interrupted and context.interrupt_level == 1
    controller.end(task=active_task)
    assert controller._invalidate_callback is None


def test_failed_turn_notifies_explicit_shell_and_saves_session():
    shell = Shell()
    session = object()
    saved = []
    controller = helpers.InterruptController()

    async def fail():
        raise RuntimeError("failed test turn")

    async def run():
        with pytest.raises(RuntimeError, match="failed test turn"):
            await helpers._run_with_interrupt(
                coroutine=fail(),
                session=session,
                session_service=SimpleNamespace(save=lambda *, session: saved.append(session)),
                shell=shell,
                controller=controller,
                colors=lambda *, role: "#ff5555",
                diagnostics=diagnostics,
            )

    diagnostics = Diagnostics()
    asyncio.run(run())
    assert saved == [session]
    assert len(shell.messages) == 1 and "failed test turn" in shell.messages[0]
    assert controller._invalidate_callback is None
    assert [e["event_name"] for e in diagnostics.events] == ["terminal.agent_run_failed"]
    assert diagnostics.events[0]["values"]["error_type"] == "RuntimeError"


def test_parallel_turns_have_independent_interrupt_controllers():
    """A Ctrl+C on one session must not mutate the other run's context or UI"""
    first, second = Shell(), Shell()
    first_controller = helpers.InterruptController()
    second_controller = helpers.InterruptController()
    first_ctx = SimpleNamespace(interrupted=False, interrupt_level=0)
    second_ctx = SimpleNamespace(interrupted=False, interrupt_level=0)
    saved = []

    async def scenario():
        gate = asyncio.Event()

        async def turn():
            await gate.wait()

        service = SimpleNamespace(save=lambda *, session: saved.append(session))
        tasks = [
            asyncio.create_task(
                helpers._run_with_interrupt(
                    coroutine=turn(),
                    session=name,
                    agent_context=ctx,
                    session_service=service,
                    shell=shell,
                    controller=controller,
                    colors=lambda *, role: "#ff5555",
                    diagnostics=diagnostics,
                )
            )
            for name, ctx, shell, controller in (
                ("first", first_ctx, first, first_controller),
                ("second", second_ctx, second, second_controller),
            )
        ]
        await asyncio.sleep(0)
        assert first_controller.active and second_controller.active
        assert first_controller.escalate() == 1
        assert first_ctx.interrupted is True and first_ctx.interrupt_level == 1
        assert second_ctx.interrupted is False and second_ctx.interrupt_level == 0
        assert first.invalidations == 1 and second.invalidations == 0
        gate.set()
        return await asyncio.gather(*tasks)

    diagnostics = Diagnostics()
    results = asyncio.run(scenario())
    assert [was_interrupted for _, was_interrupted in results] == [True, False]
    assert sorted(saved) == ["first", "second"]
    assert not first_controller.active and not second_controller.active
    assert first_controller._invalidate_callback is None
    assert second_controller._invalidate_callback is None
    assert diagnostics.events == []


@pytest.mark.parametrize("cleanup_delay", [0, 3.4])
async def test_hard_cancel_waits_for_cleanup_and_allows_next_turn(monkeypatch, cleanup_delay, bound_ui_settings):
    """Preserve the process and session while interrupted work finishes cleanup"""
    controller = helpers.InterruptController()
    shell = Shell()
    diagnostics = Diagnostics()
    saved = []
    exits = []
    service = SimpleNamespace(save=lambda *, session: saved.append(session))
    context = SimpleNamespace(interrupted=False, interrupt_level=0, tool_cancel_scope=None)
    started = asyncio.Event()
    cleaning = asyncio.Event()
    cleaned = asyncio.Event()
    release_cleanup = asyncio.Event()
    stderr = helpers.sys.stderr
    monkeypatch.setattr(helpers.os, "_exit", lambda code: exits.append(code))

    async def interrupted_turn():
        """Keep cancellation cleanup pending until explicitly released"""
        started.set()

        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release_cleanup.wait()
            cleaned.set()

    async def next_turn():
        """Execute a subsequent request after the interrupted task ends"""
        assert cleaned.is_set()

    task = asyncio.create_task(coro=helpers._run_with_interrupt(
        coroutine=interrupted_turn(), session="interrupted", agent_context=context,
        session_service=service, shell=shell, controller=controller,
        colors=lambda *, role: "red", diagnostics=diagnostics,
    ))

    try:
        await asyncio.wait_for(fut=started.wait(), timeout=2)
        assert controller.escalate() == 1
        assert controller.escalate() == 2
        await asyncio.wait_for(fut=cleaning.wait(), timeout=2)

        for _ in range(4):
            assert controller.escalate() == 2

        assert controller.level == 2
        assert context.interrupt_level == 2
        await asyncio.sleep(delay=cleanup_delay)
        assert exits == []
        assert not task.done()
        assert saved == []
        release_cleanup.set()
        _, cancelled = await asyncio.wait_for(fut=task, timeout=2)
        assert cancelled is True
        assert context.hard_interrupted is True
        assert controller.active is False
        assert helpers.sys.stderr is stderr
        _, cancelled = await helpers._run_with_interrupt(
            coroutine=next_turn(), session="next", agent_context=context,
            session_service=service, shell=shell, controller=controller,
            colors=lambda *, role: "red", diagnostics=diagnostics,
        )
        assert cancelled is False
        assert saved == ["interrupted", "next"]
        assert diagnostics.events == []
    finally:
        release_cleanup.set()
        await task


def test_termios_capture_errors_are_reported_to_explicit_run(monkeypatch):
    first, second = Diagnostics(), Diagnostics()

    def fail(_):
        raise OSError("terminal is unavailable")

    monkeypatch.setattr(helpers.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(helpers.sys.stdin, "fileno", lambda: 0)
    monkeypatch.setattr(helpers, "_termios", SimpleNamespace(tcgetattr=fail))
    helpers._save_termios(diagnostics=first)
    assert [e["event_name"] for e in first.events] == ["terminal.termios_capture_failed"]
    assert "terminal is unavailable" in first.events[0]["message"]
    assert second.events == []


def test_recent_session_listing_error_is_scoped(bound_ui_settings):
    """Report session listing failures to the supplied diagnostics sink"""
    diagnostics = Diagnostics()

    def broken_listing(**kw):
        raise ValueError("invalid session metadata")

    helpers._build_right_content(
        sessions=SimpleNamespace(list_sessions=broken_listing),
        localize=lambda *, key, **kwargs: key,
        colors=lambda *, role: "#fff",
        diagnostics=diagnostics,
    )
    assert len(diagnostics.events) == 1
    assert diagnostics.events[0]["event_name"] == "terminal.recent_sessions_failed"
    assert "ValueError" in diagnostics.events[0]["values"]["traceback"]
