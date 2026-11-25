import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.subagents.control import SubagentControl
from necli.infrastructure.tools.runtime.cancellation import CancellationScope


def make_control() -> SubagentControl:
    """Build a control with a real cancellation scope over a no-op process port"""
    return SubagentControl(
        cancellation_factory=lambda: CancellationScope(
            processes=SimpleNamespace(cancel_background=lambda **kwargs: None)
        )
    )


def test_request_cancel_accepts_first_request_and_rejects_repeat() -> None:
    """Cancellation state flips exactly once and repeat requests are refused"""
    control = make_control()
    assert control.request_cancel() is True
    assert control.cancel_requested is True
    assert control.request_cancel() is False


def test_request_cancel_passes_tool_thread_flag_to_bound_callback() -> None:
    """The bound cancellation callback receives the recorded thread state"""
    calls = []
    control = make_control()
    control.set_in_tool_thread(in_tool_thread=True)
    control.bind_cancel(callback=lambda in_tool_thread: calls.append(in_tool_thread))
    control.request_cancel()
    assert calls == [True]


def test_request_cancel_cancels_bound_background_job() -> None:
    """Cancellation reaches the job bound to the scope"""
    cancelled_jobs = []
    processes = SimpleNamespace(cancel_background=lambda *, job_id: cancelled_jobs.append(job_id))
    control = SubagentControl(cancellation_factory=lambda: CancellationScope(processes=processes))
    control.cancel_scope.bind_job(job_id="job-1")

    control.request_cancel()

    assert cancelled_jobs == ["job-1"]


@pytest.mark.parametrize("in_tool_thread", [False, True])
def test_request_cancel_interrupts_bound_task_immediately(in_tool_thread: bool) -> None:
    """Cancel the bound task without waiting for active tool execution"""

    async def check_cancellation() -> None:
        """Interrupt an active task while leaving an unrelated task running"""
        control = make_control()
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
