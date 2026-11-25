import asyncio
import os
import select
import struct
import subprocess
import sys
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

if sys.platform != "win32":
    import fcntl
    import pty
    import termios

from necli.core.models.interaction import PollAnswer, PollRequest, PollStep
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.poll import PollTool
from necli.interfaces.cli.commands.poll_interaction import TerminalInteractionPort
from necli.interfaces.cli.ui import poll
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram import poll as telegram_poll
from necli.interfaces.telegram.poll import TelegramPollInteraction


def _telegram(*, monkeypatch, message_id=17, language="en"):
    """Create a Telegram interaction without requiring keyboard dependencies"""
    bridge = AsyncMock(send_immediate=AsyncMock(return_value=message_id))
    interaction = TelegramPollInteraction(
        bridge=bridge, state=object(),
        localization=Localization(settings=Mock(get=Mock(return_value=language))), diagnostics=Mock(),
    )
    monkeypatch.setattr(interaction, "_poll_keyboard", lambda **kwargs: None)
    return interaction


async def _wait_for_poll(*, interaction, poll_id, task):
    """Wait boundedly until the requested Telegram step accepts callbacks"""

    async def wait():
        """Yield until the pending step is registered or the task ends"""
        while poll_id not in interaction._pending:
            if task.done():
                await task
                raise AssertionError("Poll ended before registering the requested step")
            await asyncio.sleep(delay=0)

    await asyncio.wait_for(fut=wait(), timeout=1)


@pytest.mark.asyncio
async def test_cli_timeout_skips_remaining_steps(monkeypatch):
    """Expire a real overlay timer and skip subsequent questions"""
    opened = []

    async def run_overlay(*, overlay):
        """Wait for the overlay's own timeout result"""
        opened.append(overlay)
        overlay.future = asyncio.get_running_loop().create_future()
        return await overlay.future

    monkeypatch.setattr(poll, "get_shell", lambda: SimpleNamespace(run_overlay=run_overlay))
    monkeypatch.setattr(poll, "_POLL_TIMEOUT", 0.01)
    answers = await asyncio.wait_for(fut=poll._run_poll(steps=[
        {"question": "first", "options": ["a"]},
        {"question": "second", "options": ["b"]},
    ]), timeout=1)
    assert answers == [
        {"question": "first", "answer": "(пропущено)"},
        {"question": "second", "answer": "(пропущено)"},
    ]
    assert len(opened) == 1
    assert opened[0].question == "first"


@pytest.mark.asyncio
async def test_cli_first_input_dismisses_timeout(monkeypatch):
    """Keep the overlay active past its deadline after navigation input"""

    async def run_overlay(*, overlay):
        """Navigate, wait beyond the deadline, and submit the selection"""
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="down", event=None)
        assert overlay.time_left == 0
        await asyncio.sleep(delay=0.05)
        assert not overlay.future.done()
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    monkeypatch.setattr(poll, "get_shell", lambda: SimpleNamespace(run_overlay=run_overlay))
    monkeypatch.setattr(poll, "_POLL_TIMEOUT", 0.01)
    assert await asyncio.wait_for(fut=poll._run_poll_step(question="q", options=["a", "b"]), timeout=1) == ("b", False)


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
    expected = "(отменено)"
    if multiple:
        expected = ["(отменено)"]
    assert await asyncio.wait_for(fut=overlay.future, timeout=1) == expected


@pytest.mark.asyncio
async def test_cli_cancellation_continues_and_joins_answers(monkeypatch):
    """Keep cancellation as an answer and run later steps through the terminal port"""
    step = AsyncMock(side_effect=[(["a, b", "c"], False), ("(отменено)", False), ("last", False)])
    monkeypatch.setattr(poll, "_run_poll_step", step)
    monkeypatch.setattr(poll, "run_ui_sync", lambda *, coro, shell: asyncio.run(main=coro))
    monkeypatch.setattr(poll, "get_shell", lambda: None)
    request = PollRequest(steps=tuple(PollStep(question=q, options=("a",)) for q in ("first", "second", "third")))
    assert await TerminalInteractionPort().poll(request=request) == (
        PollAnswer(question="first", selections=("a, b, c",)),
        PollAnswer(question="second", selections=("(отменено)",)),
        PollAnswer(question="third", selections=("last",)),
    )
    assert step.await_count == 3


@pytest.mark.parametrize("key,answer", [("enter", "a"), ("ctrl-c", "(отменено)")])
def test_legacy_first_wait_is_bounded(monkeypatch, key, answer):
    """Use a bounded initial readiness wait for submission and cancellation"""
    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 7))
    monkeypatch.setattr(poll, "raw_mode", nullcontext)
    monkeypatch.setattr(poll, "drain_keys", lambda: key)
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "question")
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)
    readiness = Mock(return_value=True)
    monkeypatch.setattr(poll, "wait_for_key", readiness)
    assert poll._run_poll_step_legacy(question="q", options=["a"]) == (answer, False)
    assert readiness.call_count == 1
    assert 0 < readiness.call_args.kwargs["timeout"] <= 1


def test_legacy_input_disables_deadline(monkeypatch):
    """Switch to an indefinite readiness wait after the first navigation key"""
    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 7))
    monkeypatch.setattr(poll, "raw_mode", nullcontext)
    keys = iter(["down", "enter"])
    monkeypatch.setattr(poll, "drain_keys", lambda: next(keys))
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "question")
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)
    readiness = Mock(return_value=True)
    monkeypatch.setattr(poll, "wait_for_key", readiness)
    assert poll._run_poll_step_legacy(question="q", options=["a", "b"]) == ("b", False)
    assert 0 < readiness.call_args_list[0].kwargs["timeout"] <= 1
    assert readiness.call_args_list[1].kwargs["timeout"] is None


def test_legacy_timeout(monkeypatch):
    """Return a timed-out skip when no input arrives before the deadline"""
    monkeypatch.setattr(poll.sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: 7))
    monkeypatch.setattr(poll, "raw_mode", nullcontext)
    monkeypatch.setattr(poll, "_render_poll", lambda **kwargs: "question")
    monkeypatch.setattr(poll, "_clear_lines", lambda **kwargs: None)
    monkeypatch.setattr(poll, "_POLL_TIMEOUT", 0.01)
    monkeypatch.setattr(poll, "wait_for_key", lambda **kwargs: False)
    assert poll._run_poll_step_legacy(question="q", options=["a"]) == ("(пропущено)", True)


@pytest.mark.asyncio
@pytest.mark.parametrize("selected", [False, True])
async def test_telegram_multiple_submission(monkeypatch, selected):
    """Return the skip label or retain each checked option independently"""
    interaction = _telegram(monkeypatch=monkeypatch)
    task = asyncio.create_task(coro=interaction.poll(request=PollRequest(steps=(
        PollStep(question="q", options=("a, b", "c"), multiple=True),
    ))))
    await _wait_for_poll(interaction=interaction, poll_id="1", task=task)
    if selected:
        await interaction.handle_callback(data="poll:1:opt:0", callback_query=object())
        await interaction.handle_callback(data="poll:1:opt:1", callback_query=object())
    await interaction.handle_callback(data="poll:1:done", callback_query=object())
    selections = ("(пропущено)",)
    if selected:
        selections = ("a, b", "c")
    assert await asyncio.wait_for(fut=task, timeout=1) == (PollAnswer(question="q", selections=selections),)


@pytest.mark.asyncio
async def test_empty_multi_selection_is_skip_label():
    """Return the skip label when the overlay submits no checked options"""
    overlay = poll._PollOverlay(question="q", options=["a"], multiple=True)
    overlay.future = asyncio.get_running_loop().create_future()
    overlay.selected = 2
    overlay.handle_key(key="enter", event=None)
    assert await asyncio.wait_for(fut=overlay.future, timeout=1) == ["(пропущено)"]


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["en", "ru"])
async def test_telegram_cancellation_continues_and_tool_formats_answers(monkeypatch, language):
    """Preserve answers across cancellation and format them independently of locale"""
    interaction = _telegram(monkeypatch=monkeypatch, language=language)
    task = asyncio.create_task(coro=interaction.poll(request=PollRequest(steps=(
        PollStep(question="first", options=("(пропущено)",)),
        PollStep(question="second", options=("a",)),
        PollStep(question="third", options=("b",)),
    ))))
    await _wait_for_poll(interaction=interaction, poll_id="1", task=task)
    await interaction.handle_callback(data="poll:1:opt:0", callback_query=object())
    await _wait_for_poll(interaction=interaction, poll_id="2", task=task)
    await interaction.handle_callback(data="poll:2:cancel", callback_query=object())
    await _wait_for_poll(interaction=interaction, poll_id="3", task=task)
    await interaction.handle_callback(data="poll:3:opt:0", callback_query=object())
    answers = await asyncio.wait_for(fut=task, timeout=1)
    assert answers == (
        PollAnswer(question="first", selections=("(пропущено)",)),
        PollAnswer(question="second", selections=("(отменено)",)),
        PollAnswer(question="third", selections=("b",)),
    )
    result = await PollTool(interaction_port=Mock(poll=AsyncMock(return_value=answers))).execute(
        call=ToolCall(command="poll", tool_name="poll", args={"steps": [{"question": "q", "options": []}]}),
    )
    assert result.output == "Q: first\nA: (пропущено)\n\nQ: second\nA: (отменено)\n\nQ: third\nA: b"
    assert result.status == "ok"


@pytest.mark.asyncio
async def test_telegram_timeout_skips_remaining_steps(monkeypatch):
    """Expire the Telegram step and avoid sending later questions"""
    interaction = _telegram(monkeypatch=monkeypatch)
    monkeypatch.setattr(telegram_poll, "_STEP_TIMEOUT", 0.01)
    request = PollRequest(steps=(PollStep(question="q", options=("a",)), PollStep(question="next", options=("b",))))
    assert await asyncio.wait_for(fut=interaction.poll(request=request), timeout=1) == (
        PollAnswer(question="q", selections=("(пропущено)",)),
        PollAnswer(question="next", selections=("(пропущено)",)),
    )
    assert interaction._bridge.send_immediate.await_count == 1
    assert not interaction.has_pending


@pytest.mark.asyncio
async def test_telegram_delivery_failure_skips_remaining_steps(monkeypatch):
    """Skip this and later questions when Telegram cannot deliver the message"""
    interaction = _telegram(monkeypatch=monkeypatch, message_id=None)
    request = PollRequest(steps=(PollStep(question="q", options=()), PollStep(question="next", options=())))
    assert await asyncio.wait_for(fut=interaction.poll(request=request), timeout=1) == (
        PollAnswer(question="q", selections=("(пропущено)",)),
        PollAnswer(question="next", selections=("(пропущено)",)),
    )
    assert interaction._bridge.send_immediate.await_count == 1
    assert not interaction.has_pending


@pytest.mark.skipif(condition=sys.platform == "win32", reason="POSIX terminal required")
@pytest.mark.parametrize("key,answer", [(b"\r", "Choice"), (b"\x03", "(отменено)")])
def test_legacy_terminal_keys_submit_or_cancel_poll(key, answer, tmp_path):
    """Drive Enter and Ctrl-C through a real pseudo-terminal and key reader"""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    process = subprocess.Popen(
        args=[sys.executable, "-c", (
            "import sys\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "from necli.infrastructure.configuration.ui import UiSettingsAdapter\n"
            "from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings\n"
            "from necli.interfaces.cli.ui.poll import _run_poll_step_legacy\n"
            "settings = UiSettingsAdapter(general=SimpleNamespace(get=lambda *, key, default=None: default), "
            "file=Path(sys.argv[1]))\n"
            "with use_ui_settings(settings=settings):\n"
            "    answer, timed_out = _run_poll_step_legacy(question='Question', options=['Choice'])\n"
            "print(f'OUTCOME:{answer}:{timed_out}', flush=True)\n"
        ), str(tmp_path / "ui.toml")],
        stdin=slave, stdout=slave, stderr=slave,
        env=dict(os.environ, PYTHONPATH="src"),
    )
    os.close(fd=slave)
    try:
        output = b""
        deadline = time.monotonic() + 15
        while b"Question" not in output:
            remaining = deadline - time.monotonic()
            assert remaining > 0, "Poll did not render"
            ready, _, _ = select.select([master], [], [], remaining)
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
        assert f"OUTCOME:{answer}:False".encode() in output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(fd=master)
