import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.keys import Keys

from necli.core.models.permission import PermissionRequest, RiskAssessment
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands import activity_display, mentor_review, permission_prompt
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.commands.mentor import MentorEvaluation
from necli.interfaces.cli.commands.menus import settings
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.commands.menus.api import (
    _api_model_add,
    _validate_int,
)
from necli.interfaces.cli.commands.menus.settings import settings_interactive
from necli.interfaces.cli.commands.permission_prompt import TerminalPermissionConfirmation
from necli.interfaces.cli.ui.agent import working_view
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.configuration.settings import UIConfig
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import PanelOverlay, TextOverlay
from necli.interfaces.cli.ui.poll import _CANCELLED, _poll_hint, _PollOverlay
from necli.interfaces.cli.ui.shell_keys import ShellKeyBindings
from necli.interfaces.cli.ui.shell_output import ShellOutputMixin
from necli.interfaces.cli.ui.submissions import SUBMIT_INTERRUPT
from necli.interfaces.cli.ui.terminal import color_system_for, detect_color_depth
from necli.interfaces.shared.localization import Localization


class Settings:
    """Keep test settings isolated from persistent application state"""

    def __init__(self, **values):
        """Initialize supplied values"""
        self.values = values

    def get(self, *, key, default=None):
        """Read a value or its default"""
        return self.values.get(key, default)


@pytest.fixture(autouse=True)
def appearance(tmp_path):
    """Bind isolated production appearance settings"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    with use_ui_settings(settings=settings):
        yield settings


def ui_for(*, language="en"):
    """Compose real locale dependencies for an isolated test"""
    settings = Settings(language=language)
    return UiDependencies(settings=settings, localization=Localization(settings=settings), display=Mock())


@pytest.mark.parametrize("key", ["j", "k", "q", "3"])
def test_card_search_keys_are_text(key):
    """Search does not interpret letters and digits as browse actions"""
    async def run():
        """Attach a real buffer and a pending overlay result"""
        ui = ui_for()
        shell = SimpleNamespace(overlay_buffer=Buffer(), invalidate=lambda: None)
        overlay = CardMenu(items=[{"label": "jkq3"}], shell=shell, ui=ui)
        overlay.shell = shell
        overlay.future = asyncio.get_running_loop().create_future()
        shell.overlay_buffer.on_text_changed += lambda buffer: overlay.on_text_changed(text=buffer.text)
        shell.overlay = overlay
        ShellKeyBindings(shell=shell).build()
        binding = shell.kb.get_bindings_for_keys(keys=(Keys.Any,))[-1]
        binding.handler(SimpleNamespace(data=key))
        assert overlay.text == key
        assert not overlay.future.done()
        overlay.handle_key(key="escape", event=None)
        assert overlay.text == ""
        assert not overlay.future.done()
        overlay.handle_key(key="c-c", event=None)
        assert overlay.future.result() is None

    asyncio.run(main=run())


@pytest.mark.parametrize("key", ["c-c"])
def test_panel_exit_when_callback_returns_none(key):
    """Unconsumed custom keys cannot swallow the escape route"""
    async def run():
        """Resolve cancellation through the actual panel handler"""
        overlay = PanelOverlay(render_fn=lambda selected: "", hint_text="", total=1, on_key=lambda key, selected: None, ui=ui_for())
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key=key, event=None)
        assert overlay.future.result() is None

    asyncio.run(main=run())


def test_text_input_validation_save_and_cancel():
    """Validate text input before submission and support cancellation"""
    async def run():
        """Exercise text validation and cancellation through the overlay"""
        overlay = TextOverlay(label="Context", default="2048", validate=_validate_int, ui=ui_for())
        overlay.shell = SimpleNamespace(overlay_buffer=Buffer())
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.shell.overlay_buffer.text = "invalid"
        overlay.handle_key(key="enter", event=None)
        assert overlay.error
        assert not overlay.future.done()
        overlay.shell.overlay_buffer.text = "4096"
        overlay.handle_key(key="enter", event=None)
        assert overlay.future.result() == "4096"
        cancelled = TextOverlay(label="ID", ui=ui_for())
        cancelled.future = asyncio.get_running_loop().create_future()
        cancelled.handle_key(key="escape", event=None)
        assert cancelled.future.result() is None

    asyncio.run(main=run())


@pytest.mark.parametrize("save", [False, True])
def test_provider_model_form_one_command_or_no_write(monkeypatch, save):
    """The provider consumer performs no partial persistence"""
    async def run():
        """Call the actual provider-model editor with one form outcome"""
        if save:
            answers = iter(["m", "", "2048", "0", "1"])
        else:
            answers = iter(["m", None])

        async def choose(*args, **kwargs):
            """Supply sequential field answers or cancel before persistence"""
            return next(answers)

        monkeypatch.setattr("necli.interfaces.cli.commands.menus.api.overlays.ask_text", choose)
        providers = Mock()
        await _api_model_add(provider_id="p", services=SimpleNamespace(providers=providers), shell=Mock(), ui=ui_for())

        if save:
            providers.execute.assert_called_once()
            assert providers.execute.call_args.kwargs["command"].values["display_name"] == "m"
        else:
            providers.execute.assert_not_called()

    asyncio.run(main=run())


@pytest.mark.parametrize("language", ["en", "ru"])
def test_poll_localized_display_preserves_machine_outcomes(language, tmp_path):
    """Localized action labels do not alter poll result status or selections"""
    async def run():
        """Confirm a regular answer and cancel through the same state machine"""
        ui = ui_for(language=language)

        settings = UiSettingsAdapter(general=ui.settings, file=tmp_path / "poll.toml")
        with use_ui_settings(settings=settings):
            overlay = _PollOverlay(question="Question", options=["answer"], multiple=True)
            assert overlay.all_options[-1] == ui.localization.t(key="poll.done")
            assert ui.localization.t(key="poll.hint_mark") in _poll_hint(multiple=True)
            overlay.future = asyncio.get_running_loop().create_future()
            overlay.handle_key(key="space", event=None)
            overlay.selected = 2
            overlay.handle_key(key="enter", event=None)
            assert overlay.future.result() == ["answer"]
            cancelled = _PollOverlay(question="Question", options=["answer"], multiple=True)
            cancelled.future = asyncio.get_running_loop().create_future()
            cancelled.handle_key(key="escape", event=None)
            assert cancelled.future.result() == [_CANCELLED]

    asyncio.run(main=run())


@pytest.mark.parametrize("env,expected", [({"NO_COLOR": "1"}, "standard"), ({"TERM": "dumb"}, "standard"), ({"UI_COLOR_DEPTH": "16"}, "standard"), ({"UI_COLOR_DEPTH": "256"}, "256")])
def test_standalone_menu_depth(monkeypatch, env, expected):
    """Terminal color selection follows the configured depth or terminal type"""
    monkeypatch.delenv(name="NO_COLOR", raising=False)
    monkeypatch.delenv(name="COLORTERM", raising=False)
    monkeypatch.delenv(name="UI_COLOR_DEPTH", raising=False)
    monkeypatch.setenv(name="TERM", value="xterm")

    for key, value in env.items():
        monkeypatch.setenv(name=key, value=value)

    depth = detect_color_depth()
    assert color_system_for(depth=depth) == expected


def test_ctrl_c_preserves_draft():
    """Interrupt work without changing the current draft or cursor"""
    shell = SimpleNamespace(overlay=None, input_buffer=Buffer(), overlay_buffer=Buffer(), submissions=asyncio.Queue(), invalidate=lambda: None, _recalled_queue_count=0, _recalled_queue_drafts=[])
    ShellKeyBindings(shell=shell).build()
    shell.input_buffer.text = "draft"
    shell.input_buffer.cursor_position = 3
    binding = shell.kb.get_bindings_for_keys(keys=(Keys.ControlC,))[-1]
    binding.handler(SimpleNamespace())
    assert shell.input_buffer.text == "draft"
    assert shell.input_buffer.cursor_position == 3
    assert shell.submissions.get_nowait() == (SUBMIT_INTERRUPT, None)
    shell.kb.get_bindings_for_keys(keys=(Keys.ControlC,))[-1].handler(SimpleNamespace())
    assert shell.input_buffer.text == "draft"
    assert shell.input_buffer.cursor_position == 3
    assert shell.submissions.get_nowait() == (SUBMIT_INTERRUPT, None)


@pytest.mark.parametrize("status", [401, 429, 422, 503, 404])
def test_detached_http_failures_are_reported(status, appearance):
    """Expose detached HTTP failures through diagnostics and terminal output"""
    request = httpx.Request(method="GET", url="https://example.invalid")
    error = httpx.HTTPStatusError(message="failure", request=request, response=httpx.Response(status_code=status, request=request))
    task = Mock()
    task.cancelled.return_value = False
    task.exception.return_value = error
    task.get_name.return_value = "request"
    diagnostics = Mock()
    shell = Mock()
    state = SimpleNamespace(shell=shell, frontend_services=SimpleNamespace(settings=appearance, diagnostics=diagnostics))
    activity_display._log_task_error(task, state=state)
    values = diagnostics.record.call_args.kwargs["values"]
    assert values["error_type"] == "HTTPStatusError"
    assert values["error"] == "failure"
    assert "failure" in shell.print_block.call_args.kwargs["renderable"].plain


def test_permission_failure_visible_and_ui_reporting_failure_propagates(monkeypatch):
    """Unexpected permission failures deny and report diagnostics failures"""
    async def failed(**kwargs):
        """Represent an unexpected overlay failure"""
        raise RuntimeError("broken UI")

    monkeypatch.setattr(permission_prompt, "_is_headless", lambda: False)
    monkeypatch.setattr(permission_prompt, "_ask_menu", failed)
    diagnostics = Mock()
    confirmation = TerminalPermissionConfirmation(permissions=Mock(), diagnostics=diagnostics)
    assert not asyncio.run(main=confirmation.decide(request=PermissionRequest(operation="shell", risk=RiskAssessment(level="high")))).allowed
    diagnostics.record.assert_called_once()
    diagnostics.record.side_effect = OSError("display broken")

    with pytest.raises(OSError, match="display broken"):
        asyncio.run(main=confirmation.decide(request=PermissionRequest(operation="shell", risk=RiskAssessment(level="high"))))


def test_settings_hub_routes_existing_theme_editor(monkeypatch):
    """The interface menu opens the themes route"""
    choices = iter([0, None])
    opened = []

    async def pick(**kwargs):
        """Select themes then leave the hub"""
        assert len(kwargs["items"]) == 4
        return next(choices)

    async def generation(**kwargs):
        """Capture the existing route invocation"""
        opened.append(kwargs)

    monkeypatch.setattr(settings, "card_menu", pick)
    monkeypatch.setattr(settings, "themes_interactive", generation)
    asyncio.run(main=settings_interactive(action="ui", services=SimpleNamespace(settings=Settings()), ui=ui_for(), shell=Mock(), user_prompts=Mock(), notifications=Mock(), open_insights=Mock()))
    assert len(opened) == 1


def test_settings_dispatches_generation_editor(monkeypatch):
    """Dispatch the standalone generation settings route"""
    result = SlashResult(switch_api="p", switch_api_model="m")

    async def pick(**kwargs):
        """Return an unused menu selection"""
        return 0

    async def api(**kwargs):
        """Return an actual provider transition"""
        return result

    monkeypatch.setattr(settings, "card_menu", pick)
    monkeypatch.setattr(settings, "params_interactive", api)
    actual = asyncio.run(main=settings.settings_interactive(action="params", services=Mock(), ui=ui_for(), shell=Mock(), user_prompts=Mock(), notifications=Mock(), open_insights=Mock()))
    assert actual is None


def test_panel_callback_can_consume_escape_but_not_ctrl_c():
    """A custom callback may consume Escape while Ctrl-C cancels"""
    async def run():
        """Exercise a callback that always consumes Escape"""
        overlay = PanelOverlay(render_fn=lambda selected: "", hint_text="", total=1, on_key=lambda key, selected: (True, selected, 1), ui=ui_for())
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="escape", event=None)
        assert not overlay.future.done()
        overlay.handle_key(key="c-c", event=None)
        assert overlay.future.result() is None

    asyncio.run(main=run())


def test_working_animation_retains_localized_label(monkeypatch):
    """Working remains animated and renders its localized label"""
    settings = Settings(**{"accessibility.reduced_motion": True})
    shell = SimpleNamespace(ui=SimpleNamespace(settings=settings), overlay=None, _dynamic={"working": object()})
    assert UIConfig(settings=settings).get(path="accessibility.reduced_motion") is True
    assert ShellOutputMixin._animating(shell) is True
    monkeypatch.setattr(working_view, "get_shell", lambda: shell)
    owner = SimpleNamespace(started_at=0)
    first = working_view.WorkingRound._shimmer(owner)
    second = working_view.WorkingRound._shimmer(owner)
    assert first.plain == second.plain == "Working"


def test_mentor_rounds_and_verdict_reports_visible(monkeypatch):
    """Continue after a FAIL and clear the task after PASS"""
    reports = [MentorEvaluation(verdict="FAIL", report="Missing validation"), MentorEvaluation(verdict="PASS", report="Validation checked")]
    session = SimpleNamespace(review=AsyncMock(side_effect=reports), reset=Mock())
    state = SimpleNamespace(mentor_task="task", mentor=object(), mentor_reviewing=False, mentor_session=session, mentor_view=None, mentor_pending_messages=[], mentor_final="", workdir="/unused", session=SimpleNamespace(messages=[SimpleNamespace(role="assistant", content="answer")]), agent_run=SimpleNamespace(context=SimpleNamespace(waiting_for_background=False)), frontend_services=SimpleNamespace(settings=Settings(mentor_enabled=True, mentor_max_rounds=2), diagnostics=Mock()))
    output = []
    monkeypatch.setattr(mentor_review, "_static", lambda *, renderable: output.append(renderable))
    monkeypatch.setattr(mentor_review, "_mentor_changed_files", lambda **kwargs: "")
    monkeypatch.setattr(mentor_review, "_set_activity_status", lambda **kwargs: None)
    monkeypatch.setattr(mentor_review, "_refresh_status", lambda **kwargs: None)
    continuation = AsyncMock(return_value=True)
    asyncio.run(main=mentor_review._evaluate_completed_mentor(state=state, continue_work=continuation))
    assert session.review.await_count == 2
    assert continuation.await_args.kwargs["evaluation"].report == "Missing validation"
    continuation.assert_awaited_once()
    assert state.mentor_task == ""
    assert not state.mentor_reviewing
