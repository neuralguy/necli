import asyncio
from types import SimpleNamespace

import pytest
from prompt_toolkit.buffer import Buffer, CompletionState
from prompt_toolkit.completion import Completion
from prompt_toolkit.keys import Keys

from necli.interfaces.cli.commands.agent_queue import AgentQueue
from necli.interfaces.cli.ui import shell_keys
from necli.interfaces.cli.ui.shell_keys import ShellKeyBindings
from necli.interfaces.cli.ui.submissions import SUBMIT_EOF, SUBMIT_INTERRUPT


def _shell():
    """Create a lightweight owner with real input buffers"""
    submitted = []
    owner = SimpleNamespace(
        overlay=None,
        clipboard_text_transform=None,
        input_buffer=Buffer(),
        overlay_buffer=Buffer(),
        _row_focus=-1,
        _queued_messages=[],
        _recalled_queue_count=0,
        _recalled_queue_drafts=[],
        _changing_queue_input=False,
        mode="agent",
        on_mode_toggle=None,
        submissions=asyncio.Queue(),
        invalidate=lambda: None,
        _submit_text=submitted.append,
    )
    component = ShellKeyBindings(shell=owner)
    component.build()
    return owner, component, submitted


def _press(*, owner, key):
    """Invoke a registered keyboard handler"""
    owner.kb.get_bindings_for_keys(keys=(key,))[-1].handler(SimpleNamespace(data=""))


@pytest.mark.parametrize("handled", [True, False])
def test_ctrl_c_uses_escape_in_overlays(handled):
    """Cancel overlays through their back action without interrupting agent work"""
    owner, _, _ = _shell()
    keys = []
    results = []

    def handle_key(*, key, event):
        """Record the semantic cancellation key received by the overlay"""
        keys.append(key)
        return handled

    owner.overlay = SimpleNamespace(handle_key=handle_key, finish=lambda *, result: results.append(result))
    owner.input_buffer.text = "draft"
    _press(owner=owner, key=Keys.ControlC)
    assert keys == ["escape"]
    assert owner.submissions.empty()
    assert owner.input_buffer.text == "draft"

    if handled:
        assert results == []
    else:
        assert results == [None]


def test_ctrl_x_cuts_entire_input(monkeypatch):
    """Cut multiline input when the input field has focus"""
    owner, _, _ = _shell()
    copied = []
    cancelled = []
    owner._focus_rows = lambda: [SimpleNamespace(cancel=lambda: cancelled.append(0))]
    owner.input_buffer.text = "первая\nsecond"
    owner.input_buffer.cursor_position = 3
    monkeypatch.setattr(
        target=shell_keys, name="copy_to_clipboard",
        value=lambda *, text: copied.append(text),
    )

    _press(owner=owner, key=Keys.ControlX)

    assert copied == ["первая\nsecond"]
    assert owner.input_buffer.text == ""
    assert cancelled == []
    assert owner.submissions.empty()


@pytest.mark.parametrize(argnames="focus", argvalues=[0, 1, 2])
def test_ctrl_x_cancels_focused_task_without_cutting_input(monkeypatch, focus):
    """Cancel only a valid focused task and preserve the input and clipboard"""
    owner, _, _ = _shell()
    copied = []
    cancelled = []
    owner._focus_rows = lambda: [
        SimpleNamespace(cancel=lambda: cancelled.append(0)),
        SimpleNamespace(cancel=lambda: cancelled.append(1)),
    ]
    owner._row_focus = focus
    owner.input_buffer.text = "draft"
    owner.input_buffer.cursor_position = 2
    monkeypatch.setattr(
        target=shell_keys, name="copy_to_clipboard",
        value=lambda *, text: copied.append(text),
    )

    _press(owner=owner, key=Keys.ControlX)

    if focus < 2:
        assert cancelled == [focus]
    else:
        assert cancelled == []

    assert copied == []
    assert owner.input_buffer.text == "draft"
    assert owner.input_buffer.cursor_position == 2
    assert owner.submissions.empty()


def test_ctrl_x_preserves_input_when_clipboard_fails(monkeypatch):
    """Retain the text and cursor if the system clipboard is unavailable"""
    owner, _, _ = _shell()
    owner.input_buffer.text = "draft"
    owner.input_buffer.cursor_position = 2
    monkeypatch.setattr(
        target=shell_keys, name="copy_to_clipboard",
        value=lambda *, text: "unavailable",
    )

    with pytest.raises(expected_exception=RuntimeError, match="Clipboard copy failed: unavailable"):
        _press(owner=owner, key=Keys.ControlX)

    assert owner.input_buffer.text == "draft"
    assert owner.input_buffer.cursor_position == 2


def test_ctrl_x_empty_input_preserves_clipboard(monkeypatch):
    """Avoid replacing the clipboard when there is no input to cut"""
    owner, _, _ = _shell()
    copied = []
    monkeypatch.setattr(
        target=shell_keys, name="copy_to_clipboard",
        value=lambda *, text: copied.append(text),
    )

    _press(owner=owner, key=Keys.ControlX)

    assert copied == []


def test_ctrl_x_cuts_overlay_input(monkeypatch):
    """Cut only the active overlay field and preserve the main draft"""
    owner, _, _ = _shell()
    owner.overlay = SimpleNamespace(wants_text=True)
    owner.input_buffer.text = "main draft"
    owner.overlay_buffer.text = "overlay draft"
    copied = []
    monkeypatch.setattr(
        target=shell_keys, name="copy_to_clipboard",
        value=lambda *, text: copied.append(text),
    )

    _press(owner=owner, key=Keys.ControlX)

    assert copied == ["overlay draft"]
    assert owner.overlay_buffer.text == ""
    assert owner.input_buffer.text == "main draft"


@pytest.mark.parametrize(argnames="text", argvalues=["первая\nsecond", "   "])
def test_ctrl_d_clears_entire_input_without_exiting(text):
    """Clear all input and discard any pending exit confirmation"""
    owner, _, _ = _shell()
    owner.input_buffer.text = text
    owner.input_buffer.cursor_position = 2
    owner._confirm_exit_until = float("inf")

    _press(owner=owner, key=Keys.ControlD)

    assert owner.input_buffer.text == ""
    assert owner.input_buffer.cursor_position == 0
    assert owner._confirm_exit_until is None
    assert owner.submissions.empty()


def test_ctrl_d_preserves_two_press_exit_after_clearing(monkeypatch):
    """Require a fresh confirmation on empty input after clearing a draft"""
    owner, _, _ = _shell()
    owner.input_buffer.text = "draft"
    owner._confirm_exit_active = lambda: owner._confirm_exit_until is not None
    monkeypatch.setattr(target=shell_keys.time, name="monotonic", value=lambda: 10.0)

    _press(owner=owner, key=Keys.ControlD)
    _press(owner=owner, key=Keys.ControlD)

    assert owner._confirm_exit_until == 13.0
    assert owner.submissions.empty()

    _press(owner=owner, key=Keys.ControlD)

    assert owner._confirm_exit_until is None
    assert owner.submissions.get_nowait() == (SUBMIT_EOF, None)


def test_ctrl_d_preserves_overlay_input():
    """Leave main input and exit state untouched while an overlay handles the key"""
    owner, _, _ = _shell()
    keys = []
    owner.overlay = SimpleNamespace(
        handle_key=lambda *, key, event: keys.append(key) is None,
    )
    owner.input_buffer.text = "main draft"
    owner.overlay_buffer.text = "overlay draft"

    _press(owner=owner, key=Keys.ControlD)

    assert keys == ["c-d"]
    assert owner.input_buffer.text == "main draft"
    assert owner.overlay_buffer.text == "overlay draft"
    assert owner.submissions.empty()


def test_ctrl_c_preserves_overlay_and_queue_drafts():
    """Route back through the overlay without clearing unrelated drafts"""
    owner, _, _ = _shell()
    keys = []
    owner.overlay = SimpleNamespace(handle_key=lambda *, key, event: keys.append(key) is None)
    owner.input_buffer.text = "main\ndraft"
    owner.input_buffer.cursor_position = 3
    owner.overlay_buffer.text = "overlay draft"
    owner._recalled_queue_count = 1
    owner._recalled_queue_drafts = ["older draft"]

    _press(owner=owner, key=Keys.ControlC)

    assert keys == ["escape"]
    assert owner.input_buffer.text == "main\ndraft"
    assert owner.input_buffer.cursor_position == 3
    assert owner.overlay_buffer.text == "overlay draft"
    assert owner._recalled_queue_count == 1
    assert owner._recalled_queue_drafts == ["older draft"]
    assert owner.submissions.empty()


def test_ctrl_x_is_consumed_by_focused_overlay():
    """Route cancellation to the active overlay instead of a background row"""
    owner, _, _ = _shell()
    keys = []
    cancelled = []
    owner.overlay = SimpleNamespace(
        wants_text=False,
        handle_key=lambda *, key, event: keys.append(key) is None,
    )
    owner._focus_rows = lambda: [SimpleNamespace(cancel=lambda: cancelled.append(0))]
    owner._row_focus = 0

    _press(owner=owner, key=Keys.ControlX)

    assert keys == ["c-x"]
    assert cancelled == []


def test_keyboard_component_submits_and_interrupts():
    """Exercise input submission and cancellation"""
    owner, component, submitted = _shell()
    assert component.shell is owner
    owner._submit_text = lambda *, text: submitted.append(text)
    owner.input_buffer.text = "hello"
    _press(owner=owner, key=Keys.ControlM)
    assert submitted == ["hello"]
    assert owner.input_buffer.text == ""
    _press(owner=owner, key=Keys.ControlC)
    assert owner.submissions.get_nowait() == (SUBMIT_INTERRUPT, None)


def test_up_recalls_newest_queued_message():
    """Return the newest waiting message without changing FIFO execution order"""
    owner, _, _ = _shell()
    queue = AgentQueue(
        run_turn=None,
        run_slash=None,
        localization=None,
        diagnostics=None,
    )
    queue.submit_user(text="running")
    queue.submit_user(text="older")
    queue.submit_user(text="newer")
    owner._queued_messages = queue.pending_message_texts()
    owner.on_edit_queued = queue.pop_next_message_for_edit

    _press(owner=owner, key=Keys.Up)

    assert owner.input_buffer.text == "newer"
    assert queue.pending_message_texts() == ["older"]
    assert owner._recalled_queue_count == 1


def test_keyboard_component_modes_and_multiline():
    """Exercise mode changes and multiline input"""
    owner, _, submitted = _shell()
    _press(owner=owner, key=Keys.ControlI)
    assert owner.mode == "planning"
    owner.input_buffer.text = "line\\"
    owner.input_buffer.cursor_position = len(owner.input_buffer.text)
    _press(owner=owner, key=Keys.ControlM)
    assert owner.input_buffer.text == "line\n"
    assert submitted == []


def test_enter_submits_exact_slash_command_when_completion_is_selected():
    """An exact selected completion must execute, not swallow Enter."""
    owner, _, submitted = _shell()
    owner._submit_text = lambda *, text: submitted.append(text)
    owner.input_buffer.text = "/help"
    owner.input_buffer.cursor_position = len(owner.input_buffer.text)
    owner.input_buffer.complete_state = CompletionState(
        owner.input_buffer.document,
        completions=[Completion("/help", start_position=-5)],
        complete_index=0,
    )

    _press(owner=owner, key=Keys.ControlM)

    assert submitted == ["/help"]
    assert owner.input_buffer.text == ""


def test_enter_still_accepts_incomplete_slash_completion():
    """Selecting a different candidate fills it before it is submitted."""
    owner, _, submitted = _shell()
    owner._submit_text = lambda *, text: submitted.append(text)
    owner.input_buffer.text = "/hel"
    owner.input_buffer.cursor_position = len(owner.input_buffer.text)
    owner.input_buffer.complete_state = CompletionState(
        owner.input_buffer.document,
        completions=[Completion("/help", start_position=-4)],
        complete_index=0,
    )

    _press(owner=owner, key=Keys.ControlM)

    assert submitted == []
    assert owner.input_buffer.text == "/help"
    _press(owner=owner, key=Keys.ControlM)
    assert submitted == ["/help"]
