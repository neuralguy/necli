import asyncio
import fcntl
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.interaction import PollAnswer, PollRequest, PollStep
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.poll import PollTool
from necli.interfaces.cli.commands.poll_interaction import TerminalInteractionPort
from necli.interfaces.cli.ui import poll
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.poll import TelegramPollInteraction


@pytest.mark.asyncio
@pytest.mark.parametrize("frontend", ["cli", "telegram"])
async def test_default_wait_survives_elapsed_time(monkeypatch, frontend):
    """Keep an unanswered poll pending after simulated elapsed minutes"""
    loop = asyncio.get_running_loop()
    original_time = loop.time
    offset = 0.0

    def clock():
        """Advance event-loop deadlines without a wall-clock delay"""
        return original_time() + offset

    monkeypatch.setattr(loop, "time", clock)

    if frontend == "cli":
        captured = []

        async def run_overlay(*, overlay):
            """Attach the overlay to a live result future"""
            captured.append(overlay)
            overlay.future = loop.create_future()
            return await overlay.future

        monkeypatch.setattr(poll, "get_shell", lambda: SimpleNamespace(run_overlay=run_overlay))
        monkeypatch.setattr(poll, "is_terminal_focused", lambda: True)
        task = asyncio.create_task(coro=poll._run_poll_step(question="q", options=["a"]))
    else:
        interaction = TelegramPollInteraction(
            bridge=AsyncMock(send_immediate=AsyncMock(return_value=17)),
            state=object(), localization=Localization(settings=Mock(get=Mock(return_value="en"))), diagnostics=Mock(),
        )
        monkeypatch.setattr(interaction, "_poll_keyboard", lambda **kwargs: None)
        task = asyncio.create_task(coro=interaction.poll(request=PollRequest(steps=(PollStep(question="q", options=("a",)),))))

    await asyncio.sleep(delay=0)
    offset = 601.0

    for _ in range(5):
        await asyncio.sleep(delay=0)

    assert not task.done()

    if frontend == "cli":
        captured[0].handle_key(key="escape", event=None)
        assert await task == PollAnswer(question="q", status="cancelled")
    else:
        await interaction.handle_callback(data="poll:1:cancel", callback_query=object())
        assert await task == (PollAnswer(question="q", status="cancelled"),)


@pytest.mark.asyncio
@pytest.mark.parametrize("multiple", [False, True])
async def test_overlay_does_not_interpret_answer_labels(multiple):
    """Keep sentinel-like option text as a real user selection"""
    overlay = poll._PollOverlay(question="q", options=["(отменено)", "a, b"], multiple=multiple)
    overlay.future = asyncio.get_running_loop().create_future()
    overlay.handle_key(key="enter", event=None)

    if multiple:
        overlay.selected = len(overlay.options) + 1
        overlay.handle_key(key="enter", event=None)

    assert await overlay.future == PollAnswer(question="q", selections=("(отменено)",))


@pytest.mark.asyncio
async def test_cli_preserves_previous_answers_on_cancel(monkeypatch):
    """Retain individual selections and mark only unasked questions skipped"""
    monkeypatch.setattr(poll, "_run_poll_step", AsyncMock(side_effect=[
        PollAnswer(question="first", selections=("a, b", "c")),
        PollAnswer(question="second", status="cancelled"),
    ]))
    monkeypatch.setattr(poll, "run_ui_sync", lambda *, coro, shell: asyncio.run(coro))
    monkeypatch.setattr(poll, "get_shell", lambda: None)
    request = PollRequest(steps=tuple(PollStep(question=q, options=("a",)) for q in ("first", "second", "third")))
    answers = await TerminalInteractionPort().poll(request=request)
    assert answers == (
        PollAnswer(question="first", selections=("a, b", "c")),
        PollAnswer(question="second", status="cancelled"),
        PollAnswer(question="third", status="skipped"),
    )


@pytest.mark.parametrize("key,status", [("enter", "answered"), ("escape", "cancelled"), ("ctrl-c", "cancelled")])
def test_legacy_blocks_without_deadline(monkeypatch, key, status):
    """Use indefinite terminal readiness waits and explicit machine outcomes"""
    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 7))
    monkeypatch.setattr(poll, "raw_mode", nullcontext)
    monkeypatch.setattr(poll, "drain_keys", lambda: key)
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "question")
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)
    readiness = Mock(return_value=([7], [], []))
    monkeypatch.setattr(poll.select, "select", readiness)
    answer = poll._run_poll_step_legacy(question="q", options=["a"])
    readiness.assert_called_once_with([7], [], [], None)
    assert answer.status == status


@pytest.mark.asyncio
async def test_cli_second_answer_retains_first(monkeypatch):
    """Return both answered steps with their original selections"""
    monkeypatch.setattr(poll, "_run_poll_step", AsyncMock(side_effect=[
        PollAnswer(question="first", selections=("a",)),
        PollAnswer(question="second", selections=("b",)),
    ]))
    answers = await poll._run_poll(steps=[
        {"question": "first", "options": ["a"]},
        {"question": "second", "options": ["b"]},
    ])
    assert answers == [
        {"question": "first", "selections": ["a"], "status": "answered"},
        {"question": "second", "selections": ["b"], "status": "answered"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [False, True])
async def test_telegram_multiple_submission(monkeypatch, selected):
    """Return an explicit skip or retain each checked option independently"""
    interaction = TelegramPollInteraction(
        bridge=AsyncMock(send_immediate=AsyncMock(return_value=17)), state=object(),
        localization=Localization(settings=Mock(get=Mock(return_value="en"))), diagnostics=Mock(),
    )
    monkeypatch.setattr(interaction, "_poll_keyboard", lambda **kwargs: None)
    task = asyncio.create_task(coro=interaction.poll(request=PollRequest(steps=(
        PollStep(question="q", options=("a, b", "c"), multiple=True),
    ))))
    await asyncio.sleep(delay=0)

    if selected:
        await interaction.handle_callback(data="poll:1:opt:0", callback_query=object())
        await interaction.handle_callback(data="poll:1:opt:1", callback_query=object())

    await interaction.handle_callback(data="poll:1:done", callback_query=object())

    if selected:
        assert await task == (PollAnswer(question="q", selections=("a, b", "c")),)
    else:
        assert await task == (PollAnswer(question="q", status="skipped"),)


@pytest.mark.asyncio
async def test_empty_multi_selection_is_explicit_skip():
    """Separate an empty submission from cancellation and answer text"""
    overlay = poll._PollOverlay(question="q", options=["a"], multiple=True)
    overlay.future = asyncio.get_running_loop().create_future()
    overlay.selected = 2
    overlay.handle_key(key="enter", event=None)
    assert await overlay.future == PollAnswer(question="q", status="skipped")


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "ru"])
async def test_telegram_callbacks_keep_localization_out_of_contract(monkeypatch, language):
    """Preserve previous answers with locale-independent cancellation statuses"""
    bridge = AsyncMock(send_immediate=AsyncMock(return_value=17))
    interaction = TelegramPollInteraction(bridge=bridge, state=object(), localization=Localization(settings=Mock(get=Mock(return_value=language))), diagnostics=Mock())
    monkeypatch.setattr(interaction, "_poll_keyboard", lambda **kwargs: None)
    task = asyncio.create_task(coro=interaction.poll(request=PollRequest(steps=(
        PollStep(question="first", options=("(пропущено)",)),
        PollStep(question="second", options=("a",)),
        PollStep(question="third", options=("b",)),
    ))))
    await asyncio.sleep(delay=0)
    await interaction.handle_callback(data="poll:1:opt:0", callback_query=object())
    await asyncio.sleep(delay=0)
    await interaction.handle_callback(data="poll:2:cancel", callback_query=object())
    answers = await task
    assert answers == (
        PollAnswer(question="first", selections=("(пропущено)",)),
        PollAnswer(question="second", status="cancelled"),
        PollAnswer(question="third", status="skipped"),
    )
    result = await PollTool(interaction_port=Mock(poll=AsyncMock(return_value=answers))).execute(
        call=ToolCall(command="poll", tool_name="poll", args={"steps": [{"question": "q", "options": []}]}),
    )
    assert [answer["status"] for answer in result.data["answers"]] == ["answered", "cancelled", "skipped"]
    assert "Status: cancelled" in result.output
    assert result.data["answers"][0]["selections"] == ["(пропущено)"]


@pytest.mark.asyncio
async def test_telegram_delivery_failure_is_not_timeout(monkeypatch):
    """Propagate delivery failure rather than inventing a user outcome"""
    interaction = TelegramPollInteraction(bridge=AsyncMock(send_immediate=AsyncMock(return_value=None)), state=object(), localization=Localization(settings=Mock(get=Mock(return_value="en"))), diagnostics=Mock())
    monkeypatch.setattr(interaction, "_poll_keyboard", lambda **kwargs: None)

    with pytest.raises(RuntimeError, match="could not be delivered"):
        await interaction.poll(request=PollRequest(steps=(PollStep(question="q", options=()),)))

    assert not interaction.has_pending

@pytest.mark.parametrize("key,status", [(b"\r", "answered"), (b"\x1b", "cancelled")])
def test_legacy_real_terminal_path(key, status):
    """Drive the legacy poll through a real pseudo-terminal and key reader"""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    process = subprocess.Popen(
        args=[sys.executable, "-c", (
            "from necli.interfaces.cli.ui.poll import _run_poll_step_legacy; "
            "answer = _run_poll_step_legacy(question='Question', options=['Choice']); "
            "print(f'OUTCOME:{answer.status}:{answer.selections!r}', flush=True)"
        )],
        stdin=slave, stdout=slave, stderr=slave,
        env=dict(os.environ, PYTHONPATH="src"),
    )
    os.close(fd=slave)

    try:
        output = b""

        while b"Question" not in output:
            ready, _, _ = select.select([master], [], [], 15)
            assert ready, "Poll did not render"
            output += os.read(master, 65536)

        for _ in range(100):
            if not termios.tcgetattr(master)[3] & termios.ICANON:
                break

            time.sleep(0.01)

        assert not termios.tcgetattr(master)[3] & termios.ICANON
        assert process.poll() is None
        os.write(master, key)
        return_code = process.wait(timeout=15)

        while select.select([master], [], [], 0)[0]:
            try:
                output += os.read(master, 65536)
            except OSError:
                break

        assert return_code == 0, output.decode(errors="replace")
        assert f"OUTCOME:{status}:".encode() in output

        if status == "answered":
            assert b"('Choice',)" in output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

        os.close(fd=master)


@pytest.mark.asyncio
async def test_unfocused_cli_notifies_before_waiting(monkeypatch):
    """Notify through the existing desktop backend for a blocking question"""
    settings = Mock(get=Mock(return_value=True))
    diagnostics = Mock()
    shell = SimpleNamespace(ui=SimpleNamespace(settings=settings), _diagnostics=diagnostics,
                            run_overlay=AsyncMock(return_value=PollAnswer(question="q", selections=("a",))))
    notify = Mock(return_value=True)
    monkeypatch.setattr(poll, "get_shell", lambda: shell)
    monkeypatch.setattr(poll, "is_terminal_focused", lambda: False)
    monkeypatch.setattr(poll, "send_desktop_notification", notify)
    assert await poll._run_poll_step(question="q", options=["a"]) == PollAnswer(question="q", selections=("a",))
    notify.assert_called_once_with(title="Input required", body="q", diagnostics=diagnostics)
