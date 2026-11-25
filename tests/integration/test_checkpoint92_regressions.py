from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.infrastructure.configuration import permissions
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin


def test_working_animation_recomputes_without_model_tokens():
    """A time-sensitive callback must render on every tick even with a stable frame ID"""
    rendered = []
    counter = iter(["Working 0s", "Working 1s", "Working 2s"])
    shell = SimpleNamespace(
        app=None,
        overlay=None,
        _dynamic={"working": lambda: next(counter)},
        _dynamic_order=["working"],
        _dynamic_version=1,
        _static_tail_blank=True,
        _dyn_cache=None,
        _dynamic_zone_cache={},
        dynamic_render_metrics={"invalidations": 0, "conversions": 0, "render_seconds": 0.0},
        ui=SimpleNamespace(settings=SimpleNamespace(get=lambda *, key, default=None: default)),
        _width=lambda: 90,
        _term_rows=lambda: 24,
        _dynamic_row_budget=lambda: 24,
        _frame_id=lambda: 0,
        _resolve=lambda *, value: value() if callable(value) else value,
        _clip_dynamic_rows=lambda *, body: body,
        bridge=SimpleNamespace(to_ansi=lambda renderable, width: renderable, color_system=None),
    )
    for _ in range(3):
        rendered.append(ShellOutputMixin._dynamic_ansi(shell))
    assert rendered == ["Working 0s", "Working 1s", "Working 2s"]


def test_permission_process_bulk_replaces_older_session_grant(monkeypatch):
    """Session allow for read must not shadow later process-wide allow-all."""
    persisted = {}
    monkeypatch.setattr(
        permissions.config, "get", lambda *, key, default: persisted.get(key, default)
    )
    monkeypatch.setattr(
        permissions.config, "set_value", lambda *, key, value: persisted.__setitem__(key, value)
    )
    permissions.reset_all()
    try:
        permissions.set_decision(tool="read", decision="allow", scope="session")
        permissions.set_decision(tool="*", decision="allow", scope="process")
        assert permissions.get_decision(tool="read") == "allow"
        assert permissions.get_scope(tool="read") == "process"
        assert permissions.get_scope(tool="write") == "process"
        permissions.set_decision(tool="read", decision="deny", scope="session")
        permissions.set_decision(tool="read", decision="allow", scope="process")
        assert permissions.get_scope(tool="read") == "process"
    finally:
        permissions.reset_all()


def test_mentor_worker_events_are_private():
    """Mentor worker tool progress may not share the main terminal's event sink."""
    from necli.bootstrap import mentor as mentor_bootstrap
    from necli.core.ports.events import NullEventSink

    seen = []

    def worker_resources(**kwargs):
        seen.append(kwargs)
        return object(), object(), Mock()

    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as temp:
        monkey = pytest.MonkeyPatch()
        try:
            monkey.setattr(mentor_bootstrap, "make_subagent_worker_resources", worker_resources)
            make = mentor_bootstrap.make_mentor_session_factory(
                registry=object(),
                settings=object(),
                hooks=object(),
                diagnostics=object(),
                cancellation_factory=lambda: object(),
                background_process_control=object(),
                model_gateway=object(),
                prompt_assembler_factory=object(),
                prompt_builder=object(),
                scratch_root=Path(temp),
            )
            # Construction must not create workers. Invoking the factory should.
            session = make(
                mentor=SimpleNamespace(provider_id="x", model_id="y"),
                working_dir=temp,
                compress_history=None,
                context=SimpleNamespace(working_dir=temp),
            )
            assert session.mentor.model_id == "y"
            assert seen and isinstance(seen[0]["worker_event_sink"], NullEventSink)
        finally:
            monkey.undo()


def test_unknown_command_shows_command_and_help(monkeypatch):
    import asyncio

    from necli.infrastructure.observability.loguru_sink import LoguruDiagnosticSink
    from necli.interfaces.cli.commands import slash
    from necli.interfaces.cli.commands.definitions.contracts import SlashResult
    from necli.interfaces.cli.ui.configuration import i18n

    monkeypatch.setattr(i18n, "get_lang", lambda: "ru")
    printed = []
    state = SimpleNamespace(
        show_notice=lambda *, renderable: printed.append(renderable),
        ui=SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: "dim")),
    )
    result = asyncio.run(
        slash._handle_slash(
            cmd="/oops",
            model="test",
            session=None,
            skills=None,
            services=SimpleNamespace(diagnostics=LoguruDiagnosticSink()),
            shell=state,
        )
    )
    assert result == SlashResult()
    assert "/oops" in printed[0].plain and "/help" in printed[0].plain


@pytest.mark.asyncio
async def test_poke_uses_active_agent_selection_after_switching_model():
    """A stale blank startup provider must not break /poke after /models"""
    from necli.bootstrap.interactive_bootstrap import create_active_poke_runner

    sessions = []

    class Settings:
        def get(self, *, key, default=None):
            return ""  # Deliberately stale, as observed in the field.

    async def poke(question, context_block, *, event_sink=None):
        return "neutral", f"{question}/{context_block}"

    bootstrap = SimpleNamespace(
        settings=Settings(),
        make_api_session=lambda **kw: sessions.append(kw) or SimpleNamespace(**kw),
        make_model_helpers=lambda *, session: SimpleNamespace(poke=poke),
        make_poke_tools=None,
    )
    selected = SimpleNamespace(provider_id="agnes", model_id="agnes-2.5-flash")
    state = SimpleNamespace(agent_run=SimpleNamespace(model=selected))
    runner = create_active_poke_runner(
        state=state,
        bootstrap=bootstrap,
        initial_session=SimpleNamespace(provider_id="", model_id=""),
    )
    assert await runner(question="hi", context_block="x") == ("neutral", "hi/x")
    assert sessions == [{"provider_id": "agnes", "model_id": "agnes-2.5-flash"}]


def test_interrupted_notice_does_not_print_duplicate_status():
    from necli.core.models.agent_events import AgentNotice
    from necli.interfaces.cli.ui.agent.presenter import RichAgentPresenter

    presenter = object.__new__(RichAgentPresenter)
    messages = []
    presenter._render_status = lambda *, event: messages.append(event)
    presenter._render_notice(event=AgentNotice(code="agent.interrupted", parameters={}))
    assert messages == []


@pytest.mark.asyncio
async def test_mentor_disable_clears_row_in_menu(monkeypatch):
    from necli.interfaces.cli.commands.definitions import interactive

    choices = iter([0, None])

    async def choose(**kwargs):
        return next(choices)

    monkeypatch.setattr(interactive, "mentor_menu", choose)
    updates = []
    stored = {"mentor_enabled": True}
    settings = SimpleNamespace(
        get=lambda *, key, default=None: stored.get(key, default),
        set_value=lambda *, key, value: stored.__setitem__(key, value),
    )
    shell = SimpleNamespace(
        ui=SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kw: key)),
        set_mentor=lambda **kwargs: updates.append(kwargs),
    )
    ctx = SimpleNamespace(shell=shell, services=SimpleNamespace(settings=settings))
    result = await interactive.mentor(context=ctx)
    assert result.mentor_action == "disable"
    assert not stored["mentor_enabled"]
    assert updates == [{"text": ""}]
