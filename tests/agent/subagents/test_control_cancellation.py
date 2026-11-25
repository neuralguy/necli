"""Immediate bound-task cancellation through subagent controls from any thread."""
from __future__ import annotations

import asyncio
import threading
import time

from tests.agent.subagents.helpers import control


def test_request_cancel_from_foreign_thread_cancels_bound_task_immediately():
    """Wake the owning loop and cancel the bound task without waiting for loop I/O"""

    async def scenario():
        """Suspend one task on an event without timers so only cancellation can finish it"""
        bound = asyncio.create_task(coro=asyncio.Event().wait())
        one = control()
        one.bind_task(task=bound)
        threading.Thread(target=one.request_cancel).start()
        started = time.monotonic()
        _done, pending = await asyncio.wait({bound}, timeout=5)

        assert not pending
        assert bound.cancelled()
        assert time.monotonic() - started < 2

    asyncio.run(scenario())
