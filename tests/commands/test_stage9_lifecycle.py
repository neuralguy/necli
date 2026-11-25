import asyncio
from contextlib import nullcontext
from io import StringIO
from types import SimpleNamespace

import pytest
from rich.console import Console

from necli.interfaces.shared.localization import Localization

import necli.interfaces.cli.commands.terminal_runtime as lifecycle
from necli.interfaces.cli.commands.terminal_runtime import TerminalCallbacks
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_USER


class FakeConsole:
    """Capture terminal output and welcome rendering"""

    def print(self, *args, **kwargs):
        """Accept terminal output"""

    def capture(self):
        """Return a context manager for welcome output"""
        return self

    def __enter__(self):
        """Start capturing output"""
        self.output = ""
        return self

    def __exit__(self, *args):
        """Stop capturing output"""

    def get(self):
        """Return captured welcome output"""
        return self.output


class FakeBridge:
    """Represent an inactive external messaging bridge"""

    is_running = False

    def clear_queued_message(self, **kwargs):
        """Accept the terminal queue's pending-message callback"""

    def show_queued_message(self, **kwargs):
        """Accept the terminal queue's queued-message callback"""

    def send(self, **kwargs):
        """Accept lifecycle status notices"""


class FakeLifecycle:
    """Provide terminal integrations and owned maintenance resources"""

    def __init__(self, runtime):
        """Initialize the lifecycle with its attached runtime"""
        self.runtime = runtime
        self.registry = SimpleNamespace(names=lambda: [])
        self.integrations = SimpleNamespace(mcp_status=lambda: [])
        self.closed = 0
        self.maintenance = SimpleNamespace(task=lambda **kwargs: None)

    async def start(self):
        """Return configured integration counts"""
        return 0, 0

    def start_maintenance(self, *, provider_service, provider_ids, update_check):
        """Start lifecycle maintenance for authenticated providers"""

    async def close(self):
        """Close lifecycle-owned runtime"""
        self.closed += 1
        await self.runtime.close()


class FakeRun:
    """Track the terminal execution close operations"""

    def __init__(self):
        """Initialize close tracking"""
        self.runtime = self
        self.diagnostics = SimpleNamespace()
        self.closed = 0

    async def close(self):
        """Record closure"""
        self.closed += 1


class FakeShell:
    """Provide asynchronous terminal submissions and shutdown signals"""

    def __init__(self, *, working_dir):
        """Initialize a shell that waits until stopped"""
        self.submissions = asyncio.Queue()
        self.stopped = asyncio.Event()
        self.app_done = asyncio.Event()
        self.ui = SimpleNamespace()
        self.submissions.put_nowait((SUBMIT_EOF, ""))

    def start(self):
        """Start the shell application task"""
        return asyncio.create_task(self._run())

    async def _run(self):
        """Wait until lifecycle cleanup stops the shell"""
        await self.stopped.wait()
        self.app_done.set()

    async def stop(self):
        """Stop the shell application"""
        self.stopped.set()

    def print_static(self, *, renderable):
        """Accept static shell output"""

    def print_exit_notice(self, *, text):
        """Accept the final shell notice"""


class FakeQueue:
    """Capture provider usage subscriptions"""

    def __init__(self):
        """Initialize unsubscribe tracking"""
        self.unsubscribed = 0

    def list_providers(self):
        """Return one authenticated provider with usage reporting"""
        return [
            SimpleNamespace(
                descriptor=SimpleNamespace(
                    capabilities=SimpleNamespace(usage_reporting=True), id="provider"
                ),
                authenticated=True,
            )
        ]

    def subscribe_usage(self, *, provider_id, listener):
        """Return a callback that records subscription cleanup"""
        return lambda: setattr(self, "unsubscribed", self.unsubscribed + 1)

    def schedule_usage_refresh(self, *, provider_id):
        """Accept a usage refresh request"""


def _callbacks(events, *, turn_done=None):
    """Create lifecycle callbacks that record meaningful operations"""

    async def turn(*, state, texts, tg_bridge, input_prefix=""):
        """Record a terminal turn"""
        events.append(("turn", texts))

        if turn_done is not None:
            turn_done.set()

    async def pump(*, state, tg_bridge=None):
        """Remain alive until lifecycle cleanup cancels the pump"""
        await asyncio.Event().wait()

    async def stop(name, *, state):
        """Record one subsystem shutdown"""
        events.append(name)

    def record(name):
        """Create a callback that records its invocation"""

        def callback(**kwargs):
            """Record the named callback invocation"""
            events.append(name)

        return callback

    return TerminalCallbacks(
        turn=turn,
        slash=record("slash"),
        immediate_slash=record("immediate"),
        telegram_pump=pump,
        background_pump=pump,
        refresh_status=record("refresh"),
        activity=record("activity"),
        replay=record("replay"),
        mirror_user=record("mirror"),
        task_done=record("task_done"),
        stop_recap=lambda *, state: stop("recap", state=state),
        stop_compression=lambda *, state: stop("compression", state=state),
        refresh_appearance=lambda: events.append("refresh_appearance"),
    )


def _prepare(monkeypatch, *, fail_save=False):
    """Inject explicit terminal state and shell dependencies without old service locators."""
    session = SimpleNamespace(id="session-id", message_count=0, compression_round_count=0)
    state = InteractiveState(session=session, cur_model="model", workdir="/tmp")
    run = FakeRun()
    state.agent_run = run
    state.frontend_runtime = SimpleNamespace(mode="agent", set_mode=lambda **values: None)
    state.lifecycle = FakeLifecycle(run)
    state.telegram_bridge = FakeBridge()
    providers = FakeQueue()
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    saved = []

    def save(*, session):
        if fail_save:
            raise RuntimeError("save failed")
        saved.append(session)

    state.frontend_services = SimpleNamespace(
        settings=settings,
        providers=providers,
        sessions=SimpleNamespace(save=save, location=lambda **kwargs: "/session"),
    )
    monkeypatch.setattr(lifecycle, "startup_check", lambda **kwargs: asyncio.sleep(0))
    monkeypatch.setattr(lifecycle, "InputPrompt", lambda **kwargs: SimpleNamespace(session=None))
    monkeypatch.setattr(lifecycle, "patch_stdout", lambda **kwargs: nullcontext())
    monkeypatch.setattr(lifecycle, "set_welcome_capture", lambda **kwargs: None)
    monkeypatch.setattr(lifecycle, "_print_welcome", lambda **kwargs: None)
    monkeypatch.setattr(lifecycle, "_save_termios", lambda **kwargs: None)
    monkeypatch.setattr(lifecycle, "paint", lambda **kwargs: kwargs.get("text", ""))
    monkeypatch.setattr(lifecycle, "t", lambda **kwargs: "cyan")

    return state, run, providers, saved


def _run(*, state, callbacks, make_shell, console=None):
    return lifecycle.run_terminal(
        model="model",
        workdir="/tmp",
        resume=None,
        console=console if console is not None else FakeConsole(),
        callbacks=callbacks,
        background_command="/background",
        resume_command="resume",
        lifecycle=state.lifecycle,
        initialize_state=lambda **kwargs: (state, 0),
        make_shell=make_shell,
        updates=SimpleNamespace(check=lambda: None),
    )


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("outcome", ["no_free", "success", "success_no_free", "failure", "exception", "exception_no_free", "timeout"])
def test_telegram_startup_shows_only_success_and_keeps_failure_diagnostics(monkeypatch, language, outcome):
    """Keep unsuccessful startup details out of terminal output and welcome data"""
    state, _run_state, _providers, _saved = _prepare(monkeypatch)
    settings = SimpleNamespace(get=lambda *, key, default=None: {
        "language": language, "telegram_enabled": True,
    }.get(key, default))
    state.frontend_services.settings = settings
    no_free = Localization(settings=settings).t(key="tg.pool_no_free")
    info = {"no_free": no_free, "success": "@test_bot", "success_no_free": no_free,
            "failure": "Connection [failed]", "exception": "Startup [error]",
            "exception_no_free": no_free,
            "timeout": "HTTP Client says - Request timeout error"}[outcome]
    recorded = []
    state.frontend_services.diagnostics = SimpleNamespace(record=lambda **kwargs: recorded.append(kwargs))

    async def set_enabled(*, enabled):
        assert enabled

        if outcome.startswith("exception") or outcome == "timeout":
            raise RuntimeError(info)

        return outcome.startswith("success"), info

    state.telegram_bridge.set_enabled = set_enabled
    output = StringIO()
    console = Console(file=output, force_terminal=False, width=200)
    welcome_info = []
    captures = []

    def print_welcome(**kwargs):
        welcome_info.append(kwargs["tg_info"])
        console.print(f"welcome: {kwargs['tg_info']}", markup=False)

    monkeypatch.setattr(lifecycle, "_print_welcome", print_welcome)
    monkeypatch.setattr(lifecycle, "set_welcome_capture", lambda **kwargs: captures.append(kwargs["capture"]))

    class StartupComplete(Exception):
        pass

    def stop_after_startup(**kwargs):
        raise StartupComplete()

    with pytest.raises(StartupComplete):
        asyncio.run(_run(state=state, callbacks=_callbacks([]), make_shell=stop_after_startup, console=console))

    expected_info = ""

    if outcome.startswith("success"):
        expected_info = info

    assert welcome_info == [expected_info]
    assert state.welcome_meta["tg_info"] == expected_info
    assert captures == [f"welcome: {expected_info}\n"]
    assert output.getvalue() == f"welcome: {expected_info}\n"

    if outcome.startswith("exception") or outcome == "timeout":
        assert len(recorded) == 1
        assert recorded[0]["level"] == "error"
        assert recorded[0]["event_name"] == "terminal.telegram_start_failed"
        assert recorded[0]["message"] == "Telegram startup failed"
        assert recorded[0]["values"]["error"] == info
        assert recorded[0]["values"]["error_type"] == "RuntimeError"
        assert f"RuntimeError: {info}" in recorded[0]["values"]["traceback"]
    elif outcome.startswith("success"):
        assert recorded == []
    else:
        assert recorded == [{
            "level": "warning",
            "event_name": "terminal.telegram_start_failed",
            "message": "Telegram startup failed",
            "values": {"error": info},
        }]


def test_run_terminal_routes_submission_and_releases_resources(monkeypatch):
    """Exercise terminal input, queue routing, and lifecycle cleanup"""
    events = []
    state, run, providers, saved = _prepare(monkeypatch)
    shell_ref = {}
    turn_done = asyncio.Event()

    class SessionShell(FakeShell):
        """Provide a user submission followed by end-of-input"""

        def __init__(self, *, working_dir):
            """Queue the test input before lifecycle starts"""
            super().__init__(working_dir=working_dir)
            shell_ref["shell"] = self
            self.submissions.get_nowait()
            self.submissions.put_nowait((SUBMIT_USER, "hello"))

        async def _run(self):
            """Wait for the real queue to execute the turn before ending input"""
            await turn_done.wait()
            self.submissions.put_nowait((SUBMIT_EOF, ""))
            await super()._run()

    asyncio.run(
        _run(
            state=state, callbacks=_callbacks(events, turn_done=turn_done), make_shell=SessionShell
        )
    )
    assert ("turn", ["hello"]) in events
    assert "mirror" in events
    assert providers.unsubscribed == 1
    assert saved == [state.session]
    assert run.closed == 2
    assert shell_ref["shell"].app_done.is_set()
    assert "recap" in events
    assert "compression" in events


def test_run_terminal_preserves_save_failure_after_releasing_resources(monkeypatch):
    """Ensure shutdown hooks execute while the session save error propagates"""
    events = []
    state, run, _providers, _saved = _prepare(monkeypatch, fail_save=True)

    with pytest.raises(RuntimeError, match="save failed"):
        asyncio.run(_run(state=state, callbacks=_callbacks(events), make_shell=FakeShell))

    assert run.closed == 2
    assert "recap" in events
    assert "compression" in events
