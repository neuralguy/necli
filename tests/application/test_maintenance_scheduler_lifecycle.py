import asyncio
import threading

import pytest

from necli.application.maintenance.scheduler import MaintenanceScheduler


@pytest.mark.asyncio
async def test_scheduler_cancels_async_and_joins_thread_worker():
    """Check shutdown cancels async work and waits for active worker completion"""
    started = asyncio.Event()
    release = threading.Event()
    completed = asyncio.Event()

    async def refresh():
        """Wait until owner shutdown cancels this refresh"""
        started.set()
        await asyncio.Event().wait()

    def work():
        """Block until the event loop releases this worker"""
        started.set()
        release.wait()
        completed.set()

    scheduler = MaintenanceScheduler()
    async_task = scheduler.schedule(name="refresh", operation=refresh, threaded=False)
    worker_task = scheduler.schedule(name="work", operation=work, threaded=True)
    await started.wait()
    await asyncio.sleep(0)
    closing = asyncio.create_task(coro=scheduler.close())
    await asyncio.sleep(0)
    assert not closing.done()
    loop = asyncio.get_running_loop()
    loop.call_soon(release.set)
    await closing
    assert async_task.cancelled()
    assert worker_task.done()
    assert completed.is_set()


@pytest.mark.asyncio
async def test_scheduler_close_propagates_operation_failure():
    """Check a failed maintenance callback remains observable at shutdown"""

    def fail():
        """Raise the operation failure"""
        raise ValueError("maintenance failed")

    scheduler = MaintenanceScheduler()
    scheduler.schedule(name="failure", operation=fail, threaded=True)

    with pytest.raises(ValueError, match="maintenance failed"):
        await scheduler.close()
