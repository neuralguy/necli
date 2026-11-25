import asyncio
import importlib
import sys
from types import ModuleType, SimpleNamespace

from click.testing import CliRunner

def get_launcher(monkeypatch, *, selection=("resolved-model", "/resolved"), startup_error=None):
    """Isolate existing unrelated legacy imports, not the launcher implementation."""
    startup = ModuleType("necli.bootstrap.interactive_bootstrap")
    runtime = ModuleType("necli.interfaces.cli.commands.terminal_runtime")
    calls = []

    async def resolve_startup(**kwargs):
        calls.append(("resolve", kwargs))
        if startup_error is not None:
            raise startup_error
        return selection

    def initialize_state(**kwargs):
        calls.append(("initialize", kwargs))
        return (SimpleNamespace(shell=None), False)

    async def run_terminal(**kwargs):
        calls.append(("terminal", kwargs))
        created = kwargs["make_shell"](working_dir=kwargs["workdir"])
        calls.append(("shell", created))
        kwargs["initialize_state"](
            model=kwargs["model"],
            workdir=kwargs["workdir"],
            resume=kwargs["resume"],
            console=kwargs["console"],
            lifecycle=kwargs["lifecycle"],
        )
        await kwargs["lifecycle"].close()

    startup.resolve_startup = resolve_startup
    startup.initialize_state = initialize_state
    runtime.run_terminal = run_terminal

    # Import the actual binder while replacing only modules still blocked by
    # their legacy imports. Nothing in the binder itself is replaced.
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "necli.bootstrap.interactive_bootstrap", startup)
        patch.setitem(sys.modules, "necli.interfaces.cli.commands.terminal_runtime", runtime)
        sys.modules.pop("necli.bootstrap.terminal_launcher", None)
        binder = importlib.import_module("necli.bootstrap.terminal_launcher")
    sys.modules.pop("necli.bootstrap.terminal_launcher", None)
    return binder.bind_interactive_invocation, calls


def make_parts():
    closes = []

    async def close():
        closes.append("closed")

    return (
        SimpleNamespace(settings=object(), container=SimpleNamespace(session_service=SimpleNamespace(history_size=lambda *, session_id: 0))),
        SimpleNamespace(close=close),
        SimpleNamespace(print=lambda _: None),
        object(),
        lambda *, working_dir: ("shell", working_dir),
        closes,
    )


def test_click_transfers_options_through_launcher_to_shell(monkeypatch):
    bind, calls = get_launcher(monkeypatch)
    from necli.interfaces.cli.commands.interactive import interactive

    bootstrap, lifecycle, console, callbacks, make_shell, closes = make_parts()
    updates = object()
    invocation = bind(
        bootstrap=bootstrap,
        lifecycle=lifecycle,
        console=console,
        callbacks=callbacks,
        make_shell=make_shell,
        background_command="\x00bg-resume",
        updates=updates,
    )
    result = CliRunner().invoke(
        interactive,
        ["-m", "chosen", "-w", "/workspace", "-r", "session-1", "-A", "provider-x"],
        obj=invocation,
    )
    assert result.exit_code == 0, result.output + str(result.exception)
    resolve_args = calls[0][1]
    assert (resolve_args["model"], resolve_args["workdir"], resolve_args["api_provider"]) == (
        "chosen",
        "/workspace",
        "provider-x",
    )
    assert resolve_args["bootstrap"] is bootstrap and resolve_args["lifecycle"] is lifecycle
    run_args = calls[1][1]
    assert run_args["model"] == "resolved-model" and run_args["workdir"] == "/resolved"
    assert run_args["resume"] == "session-1"
    assert run_args["callbacks"] is callbacks
    assert run_args["updates"] is updates
    assert run_args["background_command"] == "\x00bg-resume"
    assert run_args["resume_command"].endswith(" cli --resume")
    assert calls[2] == ("shell", ("shell", "/resolved"))
    assert calls[3][1]["bootstrap"] is bootstrap
    assert closes == ["closed"]


def test_resume_chooses_history_before_terminal_initialization(monkeypatch):
    """Offer replay scope before starting the terminal or loading persisted messages"""
    bind, calls = get_launcher(monkeypatch=monkeypatch)
    bootstrap, lifecycle, console, callbacks, make_shell, closes = make_parts()

    async def choose_history_start(*, sessions, session_id):
        """Record selection before any terminal initialization"""
        assert sessions is bootstrap.container.session_service
        assert session_id == "saved"
        assert [name for name, _ in calls] == ["resolve"]
        calls.append(("choice", session_id))
        return None

    monkeypatch.setitem(dic=bind.__globals__, name="choose_history_start", value=choose_history_start)
    invocation = bind(
        bootstrap=bootstrap, lifecycle=lifecycle, console=console, callbacks=callbacks,
        make_shell=make_shell, background_command="bg", updates=object(),
    )
    asyncio.run(main=invocation.launch(
        model=None, workdir=None, resume="saved", api_provider=None, resume_command="resume",
    ))
    assert [name for name, _ in calls] == ["resolve", "choice", "terminal", "shell", "initialize"]
    assert calls[2][1]["history_start"] is None
    assert closes == ["closed"]


def test_rejected_selection_closes_lifecycle_without_starting_shell(monkeypatch):
    bind, calls = get_launcher(monkeypatch, selection=None)
    bootstrap, lifecycle, console, callbacks, make_shell, closes = make_parts()
    invocation = bind(
        bootstrap=bootstrap,
        lifecycle=lifecycle,
        console=console,
        callbacks=callbacks,
        make_shell=make_shell,
        background_command="bg",
        updates=object(),
    )
    asyncio.run(
        invocation.launch(
            model=None, workdir=None, resume=None, api_provider="unknown", resume_command="resume"
        )
    )
    assert [name for name, _ in calls] == ["resolve"]
    assert closes == ["closed"]


def test_startup_failure_closes_lifecycle_and_propagates_error(monkeypatch):
    import pytest

    bind, calls = get_launcher(monkeypatch, startup_error=ValueError("invalid setup"))
    bootstrap, lifecycle, console, callbacks, make_shell, closes = make_parts()
    invocation = bind(
        bootstrap=bootstrap,
        lifecycle=lifecycle,
        console=console,
        callbacks=callbacks,
        make_shell=make_shell,
        background_command="bg",
        updates=object(),
    )
    with pytest.raises(ValueError, match="invalid setup"):
        asyncio.run(
            invocation.launch(
                model=None, workdir=None, resume=None, api_provider=None, resume_command="resume"
            )
        )
    assert [name for name, _ in calls] == ["resolve"]
    assert closes == ["closed"]


def test_click_without_composition_rejects_invocation():
    from necli.interfaces.cli.commands.interactive import interactive

    result = CliRunner().invoke(interactive, ["-m", "x"])
    assert result.exit_code == 1

