import asyncio
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.cli.commands.activity_display import _mirror_user_to_tg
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
    assert first is not second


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
        send_immediate.assert_awaited_once_with(text="<b>tgm.silent_disabled</b>")
    else:
        assert instance._silent_buffer == [("pending", None)]
        send_immediate.assert_awaited_once_with(text="<b>tgm.silent_enabled</b>")

    await cmd_silent(arg="", message=None, bridge=instance, localization=localization)

    assert settings.get(key="telegram_silent_mode") is bool(initial_enabled)
    assert instance.is_silent_turn is (turn_active and bool(initial_enabled))
    assert instance._silent_buffer == []
    assert instance._send_queue.get_nowait() == ("pending", None)
    assert instance._send_queue.empty()
    assert send_immediate.await_count == 2
    send_immediate.assert_any_await(text="<b>tgm.silent_enabled</b>")
    send_immediate.assert_any_await(text="<b>tgm.silent_disabled</b>")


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
    assert instance._send_queue.qsize() == 1


def test_start_failure_records_diagnostics():
    """Check connection failures report through the injected sink"""
    diagnostics = FakeDiagnostics()
    instance = bridge(diagnostics=diagnostics)

    started, info = asyncio.run(main=instance.start(token="invalid-token", chat_id=1))

    assert started is False
    assert "connection error" in info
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


