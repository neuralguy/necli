import asyncio

import pytest

from necli.interfaces.telegram.menu_state import PendingInput, TelegramMenuState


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


def test_menu_states_own_independent_tasks():
    """Verify task completion removes only the task from its owning state"""

    async def check():
        first = TelegramMenuState(diagnostics=FakeDiagnostics())
        second = TelegramMenuState(diagnostics=FakeDiagnostics())
        gate = asyncio.Event()
        first_task = first.spawn(coro=gate.wait())
        second_task = second.spawn(coro=gate.wait())
        await first.close()
        assert first_task.cancelled()
        assert second_task in second._tasks
        await second.close()

    asyncio.run(check())


def test_failed_task_is_recorded():
    """Verify a failed owned task is reported to the injected sink"""

    async def check():
        diagnostics = FakeDiagnostics()
        state = TelegramMenuState(diagnostics=diagnostics)

        async def fail():
            raise ValueError("failure")

        task = state.spawn(coro=fail())
        with pytest.raises(ValueError, match="failure"):
            await task
        await asyncio.sleep(0)
        assert diagnostics.events[0]["event_name"] == "telegram_menu_task_failed"
        assert diagnostics.events[0]["values"]["exception"] is task.exception()
        await state.close()

    asyncio.run(check())


def test_close_cancels_pending_input_and_tasks():
    """Verify closing cancels pending input and owned work"""

    async def check():
        state = TelegramMenuState(diagnostics=FakeDiagnostics())
        future = asyncio.get_running_loop().create_future()
        state.pending = PendingInput(future=future)
        gate = asyncio.Event()
        task = state.spawn(coro=gate.wait())
        await state.close()
        assert future.cancelled()
        assert task.cancelled()

    asyncio.run(check())


def test_close_is_idempotent():
    """Verify repeated close calls do not alter completed ownership"""

    async def check():
        state = TelegramMenuState(diagnostics=FakeDiagnostics())
        await state.close()
        await state.close()
        assert state._closing
        assert not state._tasks

    asyncio.run(check())
