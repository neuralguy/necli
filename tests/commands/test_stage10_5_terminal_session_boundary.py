import importlib
import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.shared.localization import Localization

def load_functions(module, names, scope, monkeypatch):
    prefix = "necli.bootstrap" if module == "interactive_bootstrap" else "necli.interfaces.cli.commands"
    target = importlib.import_module(f"{prefix}.{module}")
    for name, value in scope.items():
        if hasattr(target, name):
            monkeypatch.setattr(target, name, value)
    return {name: getattr(target, name) for name in names}


class Settings:
    def __init__(self, language="en", **values):
        self.values = {"language": language, **values}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


class FakeShell:
    def __init__(self, settings):
        self.localization = Localization(settings=settings)
        self.ui = SimpleNamespace(settings=SimpleNamespace(get=lambda *, key: ["*"]))
        self.messages = []
        self.submissions = SimpleNamespace(put_nowait=lambda *, item: self.messages.append(item))
        self.dynamic = {}
        self.status = None
        self.queued = None

    def set_dynamic(self, *, key, renderable):
        self.dynamic[key] = renderable

    def clear_dynamic(self, *, key):
        self.dynamic.pop(key, None)

    def set_status(self, status):
        self.status = status

    def set_queued_messages(self, *, messages):
        self.queued = messages


def make_state(settings, *, pending=True):
    shell = FakeShell(settings)
    return SimpleNamespace(
        shell=shell,
        frontend_services=SimpleNamespace(settings=settings),
        background_resume_blocked=False,
        agent_run=SimpleNamespace(
            context=SimpleNamespace(waiting_for_background=pending),
            runtime=SimpleNamespace(
                background=SimpleNamespace(
                    has_pending_finished=lambda: True,
                    clear_finish_event=lambda **kw: None,
                    get_finish_event=lambda: None,
                )
            ),
        ),
        agent_queue=None,
    )


def pump_scope(monkeypatch):
    scope = {"SUBMIT_BG_RESUME": "background", "SUBMIT_TG": "telegram"}
    return load_functions(
        "event_queue", ("_queue_background_resume", "_bg_pump", "_tg_pump"), scope, monkeypatch
    )


def test_background_resume_isolated_per_shell_and_own_settings(monkeypatch):
    functions = pump_scope(monkeypatch)
    enabled = make_state(Settings(background_autoresume=True))
    disabled = make_state(Settings(background_autoresume=False))
    functions["_queue_background_resume"](enabled)
    functions["_queue_background_resume"](disabled)
    assert enabled.shell.messages == [("background", None)]
    assert disabled.shell.messages == []
    enabled.background_resume_blocked = True
    functions["_queue_background_resume"](enabled)
    assert enabled.shell.messages == [("background", None)]


def test_bg_pump_sends_only_to_own_shell_and_clears_event(monkeypatch):
    functions = pump_scope(monkeypatch)
    state = make_state(Settings(background_autoresume=True))
    event = asyncio.Event()
    clear_calls = []
    state.agent_run.runtime.background.get_finish_event = lambda: event
    state.agent_run.runtime.background.clear_finish_event = lambda **kwargs: (
        clear_calls.append(kwargs),
        event.clear(),
    )

    async def run():
        task = asyncio.create_task(functions["_bg_pump"](state))
        try:
            event.set()
            await asyncio.wait_for(_until(lambda: bool(state.shell.messages)), timeout=1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert state.shell.messages == [("background", None)]
    assert clear_calls == [{"force": True}]


async def _until(condition):
    while not condition():
        await asyncio.sleep(0)


def test_telegram_pump_delivers_messages_and_slash_to_current_queue(monkeypatch):
    functions = pump_scope(monkeypatch)
    state = make_state(Settings())
    slash_calls = []
    state.agent_queue = SimpleNamespace(submit_slash=lambda **kwargs: slash_calls.append(kwargs))

    from necli.core.models.telegram import IncomingMessage
    bridge = SimpleNamespace(
        is_running=True,
        incoming_queue=asyncio.Queue(),
        schedule_coro=lambda coro: coro.close(),
        begin_task_status=lambda **kw: asyncio.sleep(0),
    )

    async def run():
        for text in ("  hello  ", "__tg_action__:new_chat", "/help"):
            bridge.incoming_queue.put_nowait(IncomingMessage(text=text, chat_id=1, user_id=2, username="user"))
        task = asyncio.create_task(functions["_tg_pump"](state, bridge))
        try:
            await asyncio.wait_for(
                _until(lambda: len(state.shell.messages) == 2 and bool(slash_calls)), timeout=1
            )
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert state.shell.messages == [("telegram", "hello"), ("telegram", "/help")]
    assert slash_calls == [{"text": "\x00tg-action:new_chat"}]


def test_terminal_presentation_uses_own_shell_for_status(monkeypatch):
    from rich.text import Text

    settings_a = Settings(language="ru")
    settings_b = Settings(language="en")
    state_a = make_state(settings_a)
    state_b = make_state(settings_b)
    projection_a = SimpleNamespace()
    projection_b = SimpleNamespace()
    state_a.projection, state_b.projection = projection_a, projection_b
    state_a.session, state_b.session = object(), object()

    functions = load_functions(
        "activity_display",
        ("_make_status_refresher", "_refresh_status"),
        {
            "asyncio": asyncio,
            "InteractiveState": object,
            "Text": Text,
            "time": SimpleNamespace(monotonic=lambda: 0),
            "t": lambda *, role, settings=None: role,
            "build_status_line": lambda *, state, extra: (
                f"status:{state.shell.localization.get_lang()}:{extra}"
            ),
            "get_current_context": lambda: None,
            "_set_activity_status": lambda **kw: None,
        },
        monkeypatch,
    )
    for state in (state_a, state_b):
        functions["_refresh_status"](state)
        assert state.shell.queued == []
    assert state_a.shell.status == "status:ru:"
    assert state_b.shell.status == "status:en:"


def startup_scope(monkeypatch):
    scope = {
        "TerminalBootstrap": object,
        "OnboardingUi": object,
        "Localization": Localization,
        "t": lambda *, role, settings=None: role,
        "default_model": lambda *, settings: settings.get(key="model", default="default"),
        "needs_onboarding": lambda **kw: False,
        "_ensure_default_provider": lambda **kw: None,
        "run_onboarding_async": lambda **kw: None,
        "_resolve_or_exit": lambda *, name, **kwargs: name,
        "os": SimpleNamespace(getcwd=lambda: "/project"),
    }
    return load_functions("interactive_bootstrap", ("resolve_startup", "initialize_state"), scope, monkeypatch)


def test_startup_resolves_provider_and_model_through_injected_settings(monkeypatch):
    functions = startup_scope(monkeypatch)
    settings_a = Settings(
        language="ru", active_api="old", active_api_model="before", model="configured"
    )
    settings_b = Settings(language="en", active_api="none", model="another")
    provider = SimpleNamespace(
        default_model="model-1", models=[SimpleNamespace(model_id="model-1")]
    )
    providers = SimpleNamespace(
        get_provider=lambda *, provider_id: provider if provider_id == "new" else None
    )
    lifecycle = SimpleNamespace(initialize_data=lambda: None)
    console = SimpleNamespace(lines=[], print=lambda line: console.lines.append(line))
    bootstrap_a = SimpleNamespace(
        settings=settings_a,
        providers=providers,
        resolve_model=lambda name: name,
        list_models=lambda: [],
    )
    bootstrap_b = SimpleNamespace(
        settings=settings_b,
        providers=providers,
        resolve_model=lambda name: name,
        list_models=lambda: [],
    )
    result = asyncio.run(
        functions["resolve_startup"](
            model=None,
            workdir=None,
            api_provider="new",
            console=console,
            lifecycle=lifecycle,
            bootstrap=bootstrap_a,
            onboarding_ui=object(),
        )
    )
    assert result == ("configured", "/project")
    assert settings_a.get(key="active_api") == "new"
    assert settings_a.get(key="active_api_model") == "model-1"
    assert settings_b.get(key="active_api") == "none"
    result = asyncio.run(
        functions["resolve_startup"](
            model=None,
            workdir="/b",
            api_provider=None,
            console=console,
            lifecycle=lifecycle,
            bootstrap=bootstrap_b,
            onboarding_ui=object(),
        )
    )
    assert result == ("another", "/b")


def test_missing_api_and_resume_messages_follow_session_language(monkeypatch):
    functions = startup_scope(monkeypatch)
    console = SimpleNamespace(lines=[], print=lambda line: console.lines.append(line))
    lifecycle = SimpleNamespace(initialize_data=lambda: None)
    for lang in ("en", "ru"):
        settings = Settings(language=lang)
        bootstrap = SimpleNamespace(
            settings=settings,
            providers=SimpleNamespace(get_provider=lambda *, provider_id: None),
            container=SimpleNamespace(
                session_service=SimpleNamespace(load=lambda *, session_id: None)
            ),
        )
        console.lines.clear()
        assert (
            asyncio.run(
                functions["resolve_startup"](
                    model=None,
                    workdir=None,
                    api_provider="missing",
                    console=console,
                    lifecycle=lifecycle,
                    bootstrap=bootstrap,
                    onboarding_ui=object(),
                )
            )
            is None
        )
        assert (
            Localization(settings=settings).t(key="boot.api_not_found", name="missing")
            in console.lines[0]
        )
        console.lines.clear()
        assert (
            functions["initialize_state"](
                model="model",
                workdir="/tmp",
                resume="not-there",
                console=console,
                lifecycle=lifecycle,
                bootstrap=bootstrap,
            )
            is None
        )
        assert (
            Localization(settings=settings).t(key="boot.session_not_found", name="not-there")
            in console.lines[0]
        )


def test_mentor_compression_calls_owned_maintenance_and_preserves_system_prompt():
    """Protect mentor review history from the deleted global model invocation."""
    from necli.interfaces.cli.commands.mentor import MentorSession
    calls = []

    async def generate(*, history_text, action):
        calls.append((history_text, action))
        return "summary", "used-model"

    runner = SimpleNamespace(
        messages=[SimpleNamespace(type="user", content="review me")],
        _build_system_prompt=lambda: "mentor system",
    )
    mentor = SimpleNamespace(_runner=runner, _compress_history=generate)
    asyncio.run(MentorSession._compress(mentor))
    assert calls == [("user: review me", "compress")]
    assert len(runner.messages) == 1
    assert runner.messages[0].content == "mentor system\n\n[Compressed mentor context]\nsummary"
