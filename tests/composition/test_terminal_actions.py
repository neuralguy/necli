from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

def binder_scope(events, monkeypatch):
    from necli.bootstrap import terminal_actions

    class Notifications:
        def __init__(self, **kwargs):
            events.append(("notifications", kwargs))

    def settings_menu(**kwargs):
        async def run(*, action):
            """Capture one configuration command for the bound run"""
            events.append(("settings", {**kwargs, "action": action}))

        return run

    def reports_menu(**kwargs):
        events.append(("reports_bound", kwargs))

        async def run():
            events.append(("reports", kwargs))

        return run

    def generation(**kwargs):
        events.append(("generate_bound", kwargs))

        async def run():
            return {"generated_for": kwargs["sessions"]}

        return run

    for name, value in {
        "DesktopNotifications": Notifications,
        "bind_settings_menu": settings_menu,
        "bind_insights_reports_menu": reports_menu,
        "bind_insights_generation": generation,
    }.items():
        monkeypatch.setattr(terminal_actions, name, value)
    return terminal_actions.bind_terminal_actions


def fake_parts(tag, with_insights=True):
    settings = object()
    localization = object()
    ui = SimpleNamespace(settings=settings, localization=localization)
    shell = SimpleNamespace(ui=ui)
    frontend = SimpleNamespace(sessions=f"sessions-{tag}")
    runtime = SimpleNamespace(background=object(), diagnostics=object())
    state = SimpleNamespace(
        permissions=object(),
        frontend_services=frontend,
        agent_run=SimpleNamespace(runtime=runtime),
        insights_analyze=(lambda *a: None) if with_insights else None,
        insights_generate=None,
        settings_action=None,
        workdir=f"/work-{tag}",
    )
    return state, shell


@pytest.mark.asyncio
async def test_actions_bound_independently_to_two_terminal_runs(monkeypatch):
    events = []
    bind = binder_scope(events, monkeypatch)
    a, shell_a = fake_parts("a")
    b, shell_b = fake_parts("b")
    prompts_a, prompts_b = object(), object()
    bind(state=a, shell=shell_a, user_prompts=prompts_a, report_directory=Path("/reports/a"))
    bind(state=b, shell=shell_b, user_prompts=prompts_b, report_directory=Path("/reports/b"))

    assert a.settings_action is not b.settings_action
    assert a.insights_generate is not b.insights_generate
    assert await a.insights_generate() == {"generated_for": "sessions-a"}
    assert await b.insights_generate() == {"generated_for": "sessions-b"}
    await a.settings_action(action="ui")
    await b.settings_action(action="prompts")
    settings = [item[1] for item in events if item[0] == "settings"]
    assert settings[0]["shell"] is shell_a and settings[0]["user_prompts"] is prompts_a
    assert settings[1]["shell"] is shell_b and settings[1]["user_prompts"] is prompts_b
    assert [item["action"] for item in settings] == ["ui", "prompts"]
    assert settings[0]["notifications"] is a.notifications
    assert settings[1]["notifications"] is b.notifications
    assert [item[1]["report_directory"] for item in events if item[0] == "reports_bound"] == [
        Path("/reports/a"),
        Path("/reports/b"),
    ]


@pytest.mark.asyncio
async def test_insights_generation_is_optional_and_permissions_are_required(monkeypatch):
    events = []
    bind = binder_scope(events, monkeypatch)
    state, shell = fake_parts("none", with_insights=False)
    bind(state=state, shell=shell, user_prompts=object(), report_directory=Path("/reports/none"))
    assert state.settings_action is not None
    assert state.insights_generate is None
    assert not [event for event in events if event[0] == "generate_bound"]
    state.permissions = None
    with pytest.raises(RuntimeError, match="permissions"):
        bind(
            state=state, shell=shell, user_prompts=object(), report_directory=Path("/reports/none")
        )
