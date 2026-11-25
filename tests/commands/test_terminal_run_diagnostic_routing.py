import asyncio
import threading
from types import SimpleNamespace

from necli.interfaces.cli.commands import git_status
from necli.interfaces.cli.commands.menus import telegram


class RecordingDiagnostics:
    def __init__(self):
        self.events = []

    def record(self, *, level, event_name, message, values):
        self.events.append((level, event_name, message, dict(values)))


def state(sink=None, **attributes):
    sink = sink or RecordingDiagnostics()
    return SimpleNamespace(
        frontend_services=SimpleNamespace(diagnostics=sink),
        telegram_bridge=None,
        **attributes,
    )


def test_git_refresh_error_belongs_to_originating_worker_run(monkeypatch, tmp_path):
    first, second = RecordingDiagnostics(), RecordingDiagnostics()
    entered, release = threading.Event(), threading.Event()
    workdir = str(tmp_path)

    def failed_git(*, workdir, on_error=None):
        entered.set()
        assert release.wait(2)
        raise OSError("disconnected worktree")

    monkeypatch.setattr(git_status, "_query_git", failed_git)
    with git_status._git_cache_lock:
        git_status._git_cache.pop(workdir, None)
        git_status._git_refreshing.discard(workdir)

    def callback(sink):
        return lambda operation, error: sink.record(
            level="debug",
            event_name="terminal.git_status_failed",
            message=operation,
            values={"error": str(error)},
        )

    git_status._git_section(workdir=workdir, on_error=callback(first))
    assert entered.wait(2)
    # A second terminal observes the same workdir refresh, but does not acquire
    # its error callback or redirect the worker's diagnostics.
    git_status._git_section(workdir=workdir, on_error=callback(second))
    release.set()
    for _ in range(200):
        with git_status._git_cache_lock:
            if workdir not in git_status._git_refreshing:
                break
        threading.Event().wait(0.01)
    assert len(first.events) == 1
    assert first.events[0][3]["error"] == "disconnected worktree"
    assert second.events == []


def test_git_subprocess_errors_use_callback_not_global_logger(monkeypatch):
    sink = RecordingDiagnostics()

    def broken(*args, **kwargs):
        raise OSError("git missing")

    monkeypatch.setattr(git_status.subprocess, "run", broken)

    def on_error(operation, error):
        sink.record(level="debug", event_name=operation, message=str(error), values={})

    assert git_status._numstat(workdir="/tmp", extra=[], on_error=on_error) == []
    assert git_status._query_git(workdir="/tmp", on_error=on_error) == ""
    assert [event[1] for event in sink.events] == ["git_numstat", "git_status"]


def test_slash_telegram_absent_records_only_to_that_session(monkeypatch):
    monkeypatch.setattr(telegram, "t", lambda *, role, settings: role)
    first, second = state(), state()
    rendered = []
    shell = SimpleNamespace(print_block=lambda **kwargs: rendered.append(kwargs))
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key), settings=SimpleNamespace(get=lambda *, key: "|"))
    asyncio.run(telegram.telegram_interactive(bridge=None, settings=object(), shell=shell, ui=ui, diagnostics=first.frontend_services.diagnostics))
    assert str(rendered[0]["renderable"]) == "tg.pool_unavailable"
    assert second.frontend_services.diagnostics.events == []


def test_pool_menu_failure_records_to_current_session(monkeypatch):
    """Report connection errors to the originating menu and diagnostic sink"""
    monkeypatch.setattr(telegram, "t", lambda *, role, settings: role)
    first, second = state(), state()
    choices = iter(("claim", None))
    rendered = []

    async def choose(self):
        """Select one failed connection action and then exit"""
        return next(choices)

    async def set_enabled(*, enabled):
        """Raise a connection failure for the current instance"""
        raise ConnectionError("bridge refused")

    monkeypatch.setattr(telegram.TelegramPoolMenu, "choose", choose)
    bridge = SimpleNamespace(enabled=False, pool_status="tg.pool_disabled", set_enabled=set_enabled, pool=SimpleNamespace(
        instance_id="one", pid=1, workdir="/work", list_bots=lambda: [],
    ))
    shell = SimpleNamespace(print_block=lambda **kwargs: rendered.append(kwargs), overlay_buffer=SimpleNamespace(text=""))
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key: key), settings=SimpleNamespace(get=lambda *, key: "|"))
    asyncio.run(telegram.telegram_interactive(bridge=bridge, settings=object(), shell=shell, ui=ui, diagnostics=first.frontend_services.diagnostics))
    _, name, message, values = first.frontend_services.diagnostics.events[0]
    assert name == "telegram.pool.action_failed"
    assert message == "ConnectionError"
    assert "bridge refused" in str(rendered[0]["renderable"])
    assert second.frontend_services.diagnostics.events == []
