import asyncio
from unittest.mock import AsyncMock

import pytest

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.commands.activity_display import _mirror_user_to_tg
from necli.interfaces.telegram.event_mirror import format_tool_result
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import cmd_silent


class FakeSettings:
    """Store configuration through the canonical settings methods"""

    def __init__(self, *, values=None):
        """Initialize configured values"""
        self.values = values or {}

    def get(self, *, key, default=None):
        """Read configured values"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Write configured values"""
        self.values[key] = value


class FakeBackground:
    """Report background work through the canonical manager method"""

    def __init__(self, *, running=False):
        """Initialize the reported state"""
        self.running_state = running

    def running(self):
        """Report the configured state"""
        return self.running_state


class FakeDiagnostics:
    """Record diagnostic events without a logging backend"""

    def __init__(self):
        """Initialize the recorded events"""
        self.events = []

    def record(self, *, level, event_name, message, values):
        """Record one diagnostic event"""
        self.events.append(
            {"level": level, "event_name": event_name, "message": message, "values": dict(values)}
        )


class FakeServices:
    """Hold fake application ports for bridge construction"""

    def __init__(self, *, settings, background):
        """Store the fake settings and background ports"""
        self.settings = settings
        self.background = background


class FakeLocalization:
    """Supply a fixed language without configuration"""

    def __init__(self, *, language="en"):
        """Initialize the supplied language"""
        self.language = language

    def get_lang(self):
        """Read the supplied language"""
        return self.language


def bridge(*, settings=None, background=None, diagnostics=None, localization=None):
    """Construct a bridge with explicit fake collaborators"""
    return TelegramBridge(
        services=FakeServices(
            settings=settings or FakeSettings(), background=background or FakeBackground()
        ),
        localization=localization or FakeLocalization(),
        diagnostics=diagnostics or FakeDiagnostics(),
    )


@pytest.mark.parametrize("background, icon", [(True, "⏳"), (False, "💻")])
async def test_task_status_and_result_messages_use_icons_without_tool_names(*, background, icon):
    """Publish tool icons and call details in status and result messages without tool names"""
    instance = bridge()
    instance.send_immediate = AsyncMock(return_value=42)
    instance.pin_message_by_id = AsyncMock(return_value=True)
    instance.edit_message_text_by_id = AsyncMock(return_value=True)
    instance.begin_turn()
    await instance.begin_task_status(text="working")
    call = ToolCall(command="run", tool_name="shell", args={"command": "run", "background": background})
    result = ToolResult(name="shell", status="ok", output="output")

    instance.record_tool_result(call=call, result=result)
    message = format_tool_result(call=call, result=result, settings=FakeSettings(), localization=FakeLocalization())

    for name, args in (
        ("read", {"path": "src/app.py"}),
        ("grep", {"pattern": "TODO", "path": "src"}),
        ("grep", {"pattern": "FIXME"}),
        ("grep", {"path": "tests", "include": "*.py"}),
        ("patch_file", {"path": "src/app.py", "patches": [{"find": "old", "replace": "new"}]}),
    ):
        instance.record_tool_result(
            call=ToolCall(command=name, tool_name=name, args=args),
            result=ToolResult(name=name, status="ok", output=""),
        )

    instance.record_tool_result(call=None, result=ToolResult(name="mcp__server__tool", status="ok", output=""))
    await instance.end_turn()

    instance.edit_message_text_by_id.assert_awaited_once_with(
        message_id=42,
        text=(
            f"working\n\n<b>Requests:</b> 0\n<b>Tokens:</b> ♻️0 · ⬆️0 · ⬇️0\n\n1. {icon} run\n"
            "2. 📖 src/app.py\n3. 🔍 TODO ➡️ src\n4. 🔍 FIXME ➡️ .\n"
            "5. 🔍 tests\n6. ✏️ src/app.py\n7. 🔌"
        ),
    )
    assert message == f"{icon}\n<pre>run</pre>\n<pre>output</pre>"


def test_task_status_formats_token_counts():
    """Show cached, uncached input and output counts in the task preview"""
    instance = bridge()
    instance._task_status_text = "working"
    instance.update_task_status(request=True, input_tokens=304400, cache_tokens=300000, output_tokens=6000)

    assert instance._task_status_summary() == (
        "working\n\n<b>Requests:</b> 1\n<b>Tokens:</b> ♻️300K · ⬆️4.4K · ⬇️6K"
    )


def test_bridge_construction_is_inert():
    """Check inert construction with isolated per-instance state"""
    diagnostics = FakeDiagnostics()
    instance = bridge(diagnostics=diagnostics)

    assert instance.is_running is False
    assert instance.chat_id is None
    assert instance.incoming_queue is None
    assert instance.agent_busy is False
    assert diagnostics.events == []


def test_bridge_state_is_per_instance():
    """Check two bridges share no mutable transport state"""
    first = bridge()
    second = bridge()

    first.begin_turn()
    first.agent_busy = True
    first._silent_buffer.append(("buffered", None))
    first._command_handlers["/status"] = lambda argument, message: None
    first._approval_seq = 5

    assert second.is_silent_turn is False
    assert second.agent_busy is False
    assert second._silent_buffer == []
    assert second._command_handlers == {}
    assert second._approval_seq == 0


def test_silent_turn_reads_injected_settings():
    """Check turn buffering follows the injected settings port"""
    settings = FakeSettings(values={"telegram_silent_mode": True})
    instance = bridge(settings=settings)
    instance.begin_turn()

    assert instance.is_silent_turn is True

    settings.values["telegram_silent_mode"] = False

    assert instance.is_silent_turn is False


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("silent", [False, True])
def test_terminal_submission_bypasses_silent_buffer_during_active_turn(*, running, silent):
    """Deliver terminal input immediately without releasing buffered assistant output"""
    instance = bridge(settings=FakeSettings(values={"telegram_silent_mode": silent}))
    instance._running = running
    instance._send_queue = asyncio.Queue()
    instance.begin_turn()
    instance.send(text="assistant reply")

    _mirror_user_to_tg(text="<terminal input>", tg_bridge=instance, state=None)

    if not running:
        assert instance._send_queue.empty()
        assert instance._silent_buffer == []
        return

    if silent:
        assert instance._silent_buffer == [("assistant reply", None)]
    else:
        assert instance._send_queue.get_nowait() == ("assistant reply", None)

    mirrored, markup = instance._send_queue.get_nowait()
    assert mirrored.endswith("&lt;terminal input&gt;")
    assert markup is None
    assert instance._send_queue.empty()


@pytest.mark.parametrize("silent", [False, True])
@pytest.mark.parametrize("message_id", [None, 42])
async def test_task_status_pins_immediately_in_both_modes(*, silent, message_id):
    """Pin a successfully sent status regardless of silent mode"""
    instance = bridge(settings=FakeSettings(values={"telegram_silent_mode": silent}))
    instance.send_immediate = AsyncMock(return_value=message_id)
    instance.pin_message_by_id = AsyncMock(return_value=True)
    instance.begin_turn()

    await instance.begin_task_status(text="working")

    if message_id is not None:
        instance.pin_message_by_id.assert_awaited_once_with(message_id=message_id)
    else:
        instance.pin_message_by_id.assert_not_awaited()

    if instance._task_status_task is not None:
        instance._task_status_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await instance._task_status_task


@pytest.mark.parametrize("message_id", [None, 42])
async def test_enabling_silent_mode_does_not_repin_current_status(*, message_id):
    """Keep the existing status pin unchanged when silent mode is enabled"""
    instance = bridge(settings=FakeSettings())
    instance.pin_message_by_id = AsyncMock(return_value=True)
    instance.begin_turn()
    instance._task_status_message_id = message_id

    await instance.set_silent_mode(enabled=True)

    instance.pin_message_by_id.assert_not_awaited()


def test_set_silent_mode_persists_through_injected_settings():
    """Check persistence without ambient configuration"""
    settings = FakeSettings()
    instance = bridge(settings=settings)

    asyncio.run(main=instance.set_silent_mode(enabled=True))

    assert settings.values["telegram_silent_mode"] is True

    asyncio.run(main=instance.set_silent_mode(enabled=False))

    assert settings.values["telegram_silent_mode"] is False


@pytest.mark.parametrize("turn_active", [False, True])
@pytest.mark.parametrize("initial_enabled", [None, False, True])
async def test_silent_command_toggles_persisted_setting_and_flushes_buffer(
    monkeypatch, *, turn_active, initial_enabled
):
    """Toggle saved delivery state independently of turn activity and flush when disabling"""
    settings = FakeSettings()

    if initial_enabled is not None:
        settings.set_value(key="telegram_silent_mode", value=initial_enabled)

    instance = bridge(settings=settings)
    instance._send_queue = asyncio.Queue()
    instance._silent_buffer.append(("pending", None))
    send_immediate = AsyncMock(return_value=None)
    monkeypatch.setattr(target=instance, name="send_immediate", value=send_immediate)
    localization = AsyncMock()
    localization.t = lambda *, key: key

    if turn_active:
        instance.begin_turn()

    await cmd_silent(arg="", message=None, bridge=instance, localization=localization)

    assert settings.get(key="telegram_silent_mode") is (not initial_enabled)
    assert instance.is_silent_turn is (turn_active and not initial_enabled)

    if initial_enabled:
        assert instance._silent_buffer == []
    else:
        assert instance._silent_buffer == [("pending", None)]

    await cmd_silent(arg="", message=None, bridge=instance, localization=localization)

    assert settings.get(key="telegram_silent_mode") is bool(initial_enabled)
    assert instance.is_silent_turn is (turn_active and bool(initial_enabled))
    assert instance._silent_buffer == []
    assert instance._send_queue.get_nowait() == ("pending", None)
    assert instance._send_queue.empty()
    assert send_immediate.await_count == 2


async def test_task_status_survives_background_wait_and_flushes_final_update():
    """Keep one status and its counters across a waiting turn and its continuation"""
    instance = bridge()
    instance.send_immediate = AsyncMock(return_value=42)
    instance.pin_message_by_id = AsyncMock(return_value=True)
    instance.edit_message_text_by_id = AsyncMock(return_value=True)
    instance.begin_turn()
    await instance.begin_task_status(text="working")
    task = instance._task_status_task
    instance.update_task_status(request=True, input_tokens=100)
    await instance.end_turn(waiting=True)
    assert instance._task_status_task is task
    assert not task.done()
    assert instance._task_status_message_id == 42
    instance.begin_turn()
    instance.update_task_status(request=True, output_tokens=20)
    await instance.end_turn()
    instance.edit_message_text_by_id.assert_awaited_once_with(
        message_id=42,
        text="working\n\n<b>Requests:</b> 2\n<b>Tokens:</b> ♻️0 · ⬆️100 · ⬇️20",
    )
    assert task.cancelled()
    assert instance._task_status_message_id is None


async def test_new_task_replaces_waiting_status_without_leaking_updates():
    """Stop the previous updater when a new user task starts during a wait"""
    instance = bridge()
    instance.send_immediate = AsyncMock(side_effect=[42, 43])
    instance.pin_message_by_id = AsyncMock(return_value=True)
    instance.edit_message_text_by_id = AsyncMock(return_value=True)
    instance.begin_turn()
    await instance.begin_task_status(text="first")
    first_task = instance._task_status_task
    await instance.end_turn(waiting=True)
    instance.begin_turn()
    await instance.begin_task_status(text="second")
    assert first_task.cancelled()
    assert instance._task_status_message_id == 43
    assert instance._task_status_task is not first_task
    await instance.end_turn()
    instance.edit_message_text_by_id.assert_awaited_once_with(
        message_id=43,
        text="second\n\n<b>Requests:</b> 0\n<b>Tokens:</b> ♻️0 · ⬆️0 · ⬇️0",
    )


def test_end_turn_flushes_only_when_background_idle():
    """Check buffered delivery defers to still-running background work"""
    background = FakeBackground(running=True)
    instance = bridge(background=background)
    instance._send_queue = asyncio.Queue()
    instance._silent_buffer.append(("pending", None))

    asyncio.run(main=instance.end_turn(waiting=False))

    assert instance._silent_buffer != []

    background.running_state = False

    asyncio.run(main=instance.end_turn(waiting=False))

    assert instance._silent_buffer == []
    assert instance._send_queue.get_nowait() == ("pending", None)
    assert instance._send_queue.empty()


def test_start_failure_records_diagnostics():
    """Check connection failures report through the injected sink"""
    diagnostics = FakeDiagnostics()
    instance = bridge(diagnostics=diagnostics)

    started, _ = asyncio.run(main=instance.start(token="invalid-token", chat_id=1))

    assert started is False
    assert any(event["event_name"] == "telegram.bot.init_failed" for event in diagnostics.events)
    assert diagnostics.events[0]["level"] in {"info", "warning"}


def test_schedule_coro_reports_completion_through_instance_sink():
    """Check scheduled coroutine failures reach the constructing sink"""
    diagnostics = FakeDiagnostics()
    first = bridge(diagnostics=diagnostics)
    second = bridge(diagnostics=FakeDiagnostics())

    async def failing():
        """Raise inside a scheduled coroutine"""
        raise ValueError("scheduled failure")

    async def scenario():
        """Schedule the coroutine from a running loop"""
        first._running = True
        first._loop = asyncio.get_running_loop()
        second._running = True
        second._loop = asyncio.get_running_loop()

        def run_scheduled():
            """Schedule from another thread like external callers"""
            first.schedule_coro(coro=failing())

        await asyncio.to_thread(run_scheduled)
        await asyncio.sleep(delay=0.1)

    asyncio.run(main=scenario())

    assert any(event["event_name"] == "telegram.coroutine.failed" for event in diagnostics.events)


