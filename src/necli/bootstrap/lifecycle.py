import asyncio
from collections.abc import Callable

from necli.application.maintenance.scheduler import MaintenanceScheduler
from necli.application.memory.cleanup import MemoryCleanupService
from necli.bootstrap.integrations import create_integration_service
from necli.infrastructure.configuration import logger as runtime_logger
from necli.infrastructure.configuration.data_cleanup import maybe_cleanup
from necli.infrastructure.configuration.paths import ensure_dirs
from necli.infrastructure.tools.runtime.catalog import ToolRegistry


class ApplicationLifecycle:
    """Own application initialization, integrations, and maintenance lifetime"""

    def __init__(self, *, registry: ToolRegistry):
        """Bind one explicitly owned registry and maintenance scheduler"""
        self.registry = registry
        self.integrations = create_integration_service(registry=self.registry)
        self.runtime = None
        self.maintenance = MaintenanceScheduler()
        self._startup_task = None
        self._close_task = None
        self._stall_monitor_started = False

    def initialize_data(self) -> None:
        """Initialize persistent resources before provider or session access"""
        ensure_dirs(on_warning=runtime_logger.logger.warning)

    def _start_integrations(self) -> tuple[int, int]:
        """Start integrations under the lifecycle registry"""
        return self.integrations.start()

    async def start(self) -> tuple[int, int]:
        """Start configured integrations on a worker thread"""
        if self._close_task is not None:
            raise RuntimeError("Lifecycle is closed")

        if not self._stall_monitor_started:
            runtime_logger.start_stall_monitor()
            self._stall_monitor_started = True

        if self._startup_task is None:
            self._startup_task = asyncio.create_task(
                coro=asyncio.to_thread(self._start_integrations),
                name="integration-startup",
            )

        return await asyncio.shield(self._startup_task)

    def attach_runtime(self, *, runtime) -> None:
        """Bind one runtime to the lifecycle registry and integration service"""
        self.runtime = runtime
        runtime.background.register_event_loop(loop=asyncio.get_running_loop())

    def start_maintenance(
        self,
        *,
        working_directory: str,
        cleanup_service: MemoryCleanupService | None = None,
        provider_service=None,
        provider_ids=(),
        on_memory_activity=None,
        update_check: Callable[[], object] | None = None,
    ) -> None:
        """Schedule explicitly composed memory cleanup, update checks, and usage refreshes"""
        if cleanup_service is not None and cleanup_service.due():

            async def run_memory_cleanup():
                """Run due memory cleanup for the terminal working directory"""
                if on_memory_activity is not None:
                    on_memory_activity(active=True)

                try:
                    await cleanup_service.run(working_dir=working_directory)
                finally:
                    if on_memory_activity is not None:
                        on_memory_activity(active=False)

            self.maintenance.schedule(
                name="memory-cleanup", operation=run_memory_cleanup, threaded=False
            )

        self.maintenance.schedule(name="data-cleanup", operation=maybe_cleanup, threaded=True)
        if update_check is not None:
            self.maintenance.schedule(name="update-check", operation=update_check, threaded=True)

        if provider_service is not None:
            for provider_id in provider_ids:

                async def refresh_usage(provider_id=provider_id):
                    """Refresh usage for one authenticated provider"""
                    await provider_service.refresh_usage(provider_id=provider_id)

                self.maintenance.schedule(
                    name=f"provider-usage:{provider_id}",
                    operation=refresh_usage,
                    threaded=False,
                )

    async def _close_owned_resources(self) -> None:
        """Stop every owned resource after startup has ended"""
        try:
            if self._startup_task is not None:
                await asyncio.shield(self._startup_task)
        finally:
            try:
                if self._stall_monitor_started:
                    await runtime_logger.stop_stall_monitor_async()
            finally:
                try:
                    await self.maintenance.close()
                finally:
                    try:
                        self.integrations.close()
                    finally:
                        if self.runtime is not None:
                            await self.runtime.close()

    async def close(self) -> None:
        """Stop maintenance, integrations, and runtime resources once"""
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                coro=self._close_owned_resources(),
                name="lifecycle-close",
            )

        task = self._close_task

        if task.done():
            task.result()
            return

        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.shield(task)
            raise
