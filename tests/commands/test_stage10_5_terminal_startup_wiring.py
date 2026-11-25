import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands import terminal_runtime
from necli.interfaces.shared.localization import Localization

class InputReached(RuntimeError):
    pass


class Settings:
    def __init__(self, **values):
        self.values = values
        self.reads = []

    def get(self, *, key, default=None):
        self.reads.append(key)
        return self.values.get(key, default)


@contextmanager
def capture_console_output():
    yield SimpleNamespace(get=lambda: "")


async def simulate_terminal_startup(*, language, telegram_enabled, monkeypatch):
    settings = Settings(
        language=language,
        telegram_enabled=telegram_enabled,
        mentor_enabled=False,
        active_api="provider",
    )
    events = []

    async def set_enabled(*, enabled):
        """Record pooled startup without reading legacy token settings"""
        assert enabled
        events.append("telegram_pool_connected")
        bridge.is_running = True
        return True, "@test"

    async def stop_bridge():
        """Record when the transport stops accepting messages"""
        events.append("telegram_closed")

    bridge = SimpleNamespace(
        is_running=False, set_enabled=set_enabled, stop=stop_bridge,
        send=lambda *, text, bypass_silent: events.append((text.split(maxsplit=1)[1], bypass_silent)),
    )
    runtime = SimpleNamespace(diagnostics=object())

    async def close_run():
        events.append("run_closed")

    async def close_lifecycle():
        events.append("lifecycle_closed")

    async def start():
        return (0, 0)

    lifecycle = SimpleNamespace(
        integrations=SimpleNamespace(mcp_status=lambda: []),
        start=start,
        start_maintenance=lambda **_: None,
        maintenance=SimpleNamespace(task=lambda **_: None),
        close=close_lifecycle,
    )
    run = SimpleNamespace(runtime=runtime, close=close_run)
    sessions = SimpleNamespace(save=lambda **kwargs: events.append("session_saved"), location=lambda **kwargs: "/session")
    providers = SimpleNamespace(list_providers=lambda: [])
    state = SimpleNamespace(
        frontend_services=SimpleNamespace(
            settings=settings, providers=providers, sessions=sessions
        ),
        agent_run=run,
        session=SimpleNamespace(id="s"),
        cur_model="m",
        frontend_runtime=SimpleNamespace(mode="agent", set_mode=lambda **kw: None),
        projection=SimpleNamespace(),
        insights_tasks=SimpleNamespace(close=lambda: None),
        telegram_bridge=bridge,
    )
    console = SimpleNamespace(
        capture=capture_console_output, print=lambda *args, **kwargs: events.append("console")
    )
    shell = SimpleNamespace(
        ui=SimpleNamespace(settings=settings, localization=Localization(settings=settings)),
        mode=None,
        on_ctrl_o=None,
        on_mode_toggle=None,
    )

    def input_prompt(*, shell, ui, diagnostics, session_location):
        assert diagnostics is runtime.diagnostics
        assert session_location is sessions.location
        assert ui is shell.ui
        assert ui.settings is settings
        assert ui.localization.get_lang() == language
        events.append("input_prompt")
        raise InputReached()

    def make_shell(*, working_dir):
        assert working_dir == "/workspace"
        events.append("shell_created")
        return shell

    for name, value in {
        "t": lambda *, role, **kwargs: "#ffffff",
        "_print_welcome": lambda **kwargs: events.append("welcome"),
        "set_welcome_capture": lambda **kwargs: None,
        "InputPrompt": input_prompt,
        "MascotHooks": lambda *, shell: SimpleNamespace(check_slow_response=lambda: None),
    }.items():
        monkeypatch.setattr(terminal_runtime, name, value)
    with pytest.raises(InputReached):
        await terminal_runtime.run_terminal(
            model="m",
            workdir="/workspace",
            resume=None,
            console=console,
            callbacks=SimpleNamespace(replay=lambda **kw: None),
            background_command="bg",
            resume_command="resume",
            lifecycle=lifecycle,
            initialize_state=lambda **kw: (state, 0),
            make_shell=make_shell,
            updates=SimpleNamespace(check=lambda: None),
        )
    return events, settings.reads


def test_shell_prompt_receives_exact_ui_dependencies_and_closes_on_failure(monkeypatch):
    for lang in ("en", "ru"):
        events, reads = asyncio.run(simulate_terminal_startup(language=lang, telegram_enabled=False, monkeypatch=monkeypatch))
        assert events == [
            "welcome",
            "shell_created",
            "input_prompt",
            "session_saved",
            "run_closed",
            "lifecycle_closed",
        ]
        assert "mentor_enabled" in reads and "telegram_enabled" in reads
        assert "active_api" in reads


@pytest.mark.parametrize(
    ("language", "started", "stopped"),
    [("ru", "Агент запущен", "Агент остановлен"), ("en", "Agent started", "Agent stopped")],
)
def test_telegram_announces_terminal_lifecycle_in_run_language(*, monkeypatch, language, started, stopped):
    """Send both notices with the run locale while the transport is connected"""
    events, reads = asyncio.run(simulate_terminal_startup(language=language, telegram_enabled=True, monkeypatch=monkeypatch))
    assert events[:2] == ["telegram_pool_connected", (started, True)]
    assert "telegram_bot_token" not in reads and "telegram_chat_id" not in reads
    assert events[-5:] == ["session_saved", "run_closed", (stopped, True), "telegram_closed", "lifecycle_closed"]
