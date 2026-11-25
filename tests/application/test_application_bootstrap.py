import asyncio
import threading

import pytest

from necli.bootstrap.lifecycle import ApplicationLifecycle
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


@pytest.mark.asyncio
async def test_lifecycle_start_joins_one_registry_bound_worker(monkeypatch):
    """Check concurrent startup shares one worker and runs with its registry"""
    registry = ToolRegistry()
    lifecycle = ApplicationLifecycle(registry=registry)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def start():
        """Record registry ownership and wait for release"""
        calls.append(lifecycle.registry)
        started.set()
        release.wait()
        return 2, 3

    monkeypatch.setattr(lifecycle.integrations, "start", start)
    first = asyncio.create_task(coro=lifecycle.start())
    await asyncio.to_thread(started.wait)
    second = asyncio.create_task(coro=lifecycle.start())
    await asyncio.sleep(0)
    assert calls == [registry]
    release.set()
    assert await first == (2, 3)
    assert await second == (2, 3)

    monkeypatch.setattr(lifecycle.integrations, "close", lambda: None)
    await lifecycle.close()


@pytest.mark.asyncio
async def test_lifecycle_close_releases_resources_after_startup_failure(monkeypatch):
    """Release every owned resource when integration startup fails"""
    lifecycle = ApplicationLifecycle(registry=ToolRegistry())
    closed = []

    def fail_start():
        """Fail the integration worker"""
        raise RuntimeError("integration startup failed")

    monkeypatch.setattr(lifecycle.integrations, "start", fail_start)
    monkeypatch.setattr(
        lifecycle.maintenance,
        "close",
        lambda: asyncio.sleep(0, result=closed.append("maintenance")),
    )
    monkeypatch.setattr(lifecycle.integrations, "close", lambda: closed.append("integrations"))

    with pytest.raises(RuntimeError, match="integration startup failed"):
        await lifecycle.start()

    with pytest.raises(RuntimeError, match="integration startup failed"):
        await lifecycle.close()

    assert closed == ["maintenance", "integrations"]
    assert lifecycle._close_task.done()


@pytest.mark.asyncio
async def test_lifecycle_close_maintenance_after_monitor_failure(monkeypatch):
    """Close maintenance, integrations, and runtime if monitor shutdown fails"""
    lifecycle = ApplicationLifecycle(registry=ToolRegistry())
    lifecycle._stall_monitor_started = True
    closed = []

    async def fail_monitor():
        """Fail monitor shutdown"""
        raise RuntimeError("monitor shutdown failed")

    monkeypatch.setattr(
        "necli.bootstrap.lifecycle.runtime_logger.stop_stall_monitor_async", fail_monitor
    )
    monkeypatch.setattr(
        lifecycle.maintenance,
        "close",
        lambda: asyncio.sleep(0, result=closed.append("maintenance")),
    )
    monkeypatch.setattr(lifecycle.integrations, "close", lambda: closed.append("integrations"))

    with pytest.raises(RuntimeError, match="monitor shutdown failed"):
        await lifecycle.close()

    assert closed == ["maintenance", "integrations"]
    assert lifecycle._close_task.done()


@pytest.mark.asyncio
async def test_lifecycle_schedules_runtime_maintenance(monkeypatch):
    """Schedule runtime cleanup and join it with the lifecycle"""
    runs = []
    monkeypatch.setattr("necli.bootstrap.lifecycle.maybe_cleanup", lambda: runs.append("cleanup"))
    lifecycle = ApplicationLifecycle(registry=ToolRegistry())
    lifecycle.start_maintenance()

    assert [task.get_name() for task in lifecycle.maintenance._tasks] == ["data-cleanup"]

    await asyncio.gather(*lifecycle.maintenance._tasks)
    await lifecycle.maintenance.close()

    assert runs == ["cleanup"]


@pytest.mark.asyncio
async def test_lifecycle_close_waits_for_startup_after_caller_cancellation(monkeypatch):
    """Finish owned cleanup before propagating close caller cancellation"""
    lifecycle = ApplicationLifecycle(registry=ToolRegistry())
    started = threading.Event()
    release = threading.Event()
    closed = []

    def start():
        """Hold startup active until the test releases the worker"""
        started.set()
        release.wait()
        return 0, 0

    monkeypatch.setattr(lifecycle.integrations, "start", start)
    monkeypatch.setattr(
        lifecycle.maintenance,
        "close",
        lambda: asyncio.sleep(0, result=closed.append("maintenance")),
    )
    monkeypatch.setattr(lifecycle.integrations, "close", lambda: closed.append("integrations"))
    startup = asyncio.create_task(coro=lifecycle.start())
    await asyncio.to_thread(started.wait)
    closing = asyncio.create_task(coro=lifecycle.close())
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done()
    assert closed == []
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await closing

    await startup
    assert closed == ["maintenance", "integrations"]
    await lifecycle.close()


@pytest.mark.asyncio
async def test_lifecycle_start_rejects_closed_lifecycle():
    """Prevent resource startup after lifecycle closure"""
    lifecycle = ApplicationLifecycle(registry=ToolRegistry())
    await lifecycle.close()

    with pytest.raises(RuntimeError, match="Lifecycle is closed"):
        await lifecycle.start()
