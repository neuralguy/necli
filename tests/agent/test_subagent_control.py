import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.subagents.control import SubagentControl
from necli.infrastructure.tools.runtime.cancellation import CancellationScope


def test_request_cancel_updates_runtime_state() -> None:
    """Checks cancellation state transition and idempotency"""
    control = SubagentControl(
        cancellation_factory=lambda: CancellationScope(
            processes=SimpleNamespace(cancel_background=lambda **kwargs: None)
        )
    )
    assert control.request_cancel() is True
    assert control.cancel_requested is True
    assert control.request_cancel() is False


def test_request_cancel_calls_bound_operation() -> None:
    """Checks the bound cancellation callback receives thread state"""
    calls = []
    control = SubagentControl(
        cancellation_factory=lambda: CancellationScope(
            processes=SimpleNamespace(cancel_background=lambda **kwargs: None)
        )
    )
    control.set_in_tool_thread(in_tool_thread=True)
    control.bind_cancel(callback=lambda in_tool_thread: calls.append(in_tool_thread))
    control.request_cancel()
    assert calls == [True]


def test_request_cancel_stops_managed_job() -> None:
    """Check cancellation reaches an active managed tool job"""
    cancelled_jobs = []
    processes = SimpleNamespace(cancel_background=lambda *, job_id: cancelled_jobs.append(job_id))
    control = SubagentControl(cancellation_factory=lambda: CancellationScope(processes=processes))
    control.cancel_scope.bind_job(job_id="job-1")

    control.request_cancel()

    assert cancelled_jobs == ["job-1"]


@pytest.mark.parametrize("in_tool_thread", [False, True])
def test_bind_task_cancels_immediately(in_tool_thread: bool) -> None:
    """Cancel the bound task without waiting for active tool execution"""

    async def check_cancellation() -> None:
        """Interrupt an active task while leaving an unrelated task running"""
        control = SubagentControl(
            cancellation_factory=lambda: CancellationScope(
                processes=SimpleNamespace(cancel_background=lambda **kwargs: None)
            )
        )
        task = asyncio.create_task(coro=asyncio.sleep(delay=30))
        unrelated = asyncio.create_task(coro=asyncio.sleep(delay=30))
        control.set_in_tool_thread(in_tool_thread=in_tool_thread)
        control.bind_task(task=task)
        await asyncio.sleep(delay=0)

        try:
            assert control.request_cancel()

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(fut=task, timeout=0.5)

            assert task.cancelled()
            assert not unrelated.done()
        finally:
            unrelated.cancel()

            with pytest.raises(asyncio.CancelledError):
                await unrelated

    asyncio.run(main=check_cancellation())
