import asyncio
from collections.abc import Callable


class MaintenanceScheduler:
    """Own explicitly scheduled maintenance task lifetimes"""

    def __init__(self):
        """Initialize an empty set of owned tasks"""
        self._tasks: dict[asyncio.Task, asyncio.Task | None] = {}

    def schedule(self, *, name: str, operation: Callable, threaded: bool) -> asyncio.Task:
        """Schedule an async callback or a synchronous callback on a worker thread"""
        if threaded:
            worker = asyncio.create_task(coro=asyncio.to_thread(operation), name=f"{name}-worker")
            task = asyncio.create_task(coro=self._join_worker(worker=worker), name=name)
            self._tasks[task] = worker

        else:
            task = asyncio.create_task(coro=operation(), name=name)
            self._tasks[task] = None

        return task

    def task(self, *, name: str) -> asyncio.Task:
        """Return a scheduled task by its registered name"""
        return next(task for task in self._tasks if task.get_name() == name)

    async def _join_worker(self, *, worker: asyncio.Task) -> object:
        """Wait for thread work without allowing cancellation to detach its worker"""
        return await asyncio.shield(worker)

    async def close(self) -> None:
        """Cancel async work and await every operation, raising its failures"""
        close_task = asyncio.create_task(coro=self._close_owned_tasks(), name="maintenance-close")

        try:
            await asyncio.shield(close_task)
        except asyncio.CancelledError:
            await asyncio.shield(close_task)
            raise

    async def _close_owned_tasks(self) -> None:
        """Cancel asynchronous operations and join all owned work"""
        tasks = tuple(self._tasks)

        for task in tasks:
            if self._tasks[task] is None and not task.done():
                task.cancel()

        results = await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.gather(
                *(worker for worker in self._tasks.values() if worker is not None),
            )
        finally:
            self._tasks.clear()

        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result
