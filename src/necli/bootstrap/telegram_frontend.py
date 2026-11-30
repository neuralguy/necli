from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from functools import partial
from uuid import uuid4

from necli.application.frontend.dependencies import FrontendServices
from necli.application.permissions.policy import ConfiguredPermissionPolicy
from necli.application.telegram_pool import TelegramPoolService
from necli.core.models.tools import ToolResult
from necli.core.ports.background import BackgroundProcessControl
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.settings import SettingsPort
from necli.core.ports.user_prompts import UserPromptRepository
from necli.infrastructure.configuration.paths import BASE_DIR
from necli.infrastructure.desktop import DesktopAdapter
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.infrastructure.providers.groq_transcription import transcribe_audio
from necli.infrastructure.tools.files.telegram_documents import read_telegram_document
from necli.infrastructure.tools.shell import shell_environment
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import register_tg_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.permissions import TelegramPermissionBroker
from necli.interfaces.telegram.poll import TelegramPollInteraction
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.projection import TelegramProjection
from necli.interfaces.telegram.remote_control import TelegramRemoteControl
from necli.interfaces.telegram.subagent_views import TelegramSubagentViews


@dataclass(slots=True)
class TelegramFrontend:
    """Own a single bridge and every asynchronous UI collaborator it uses."""

    bridge: TelegramBridge
    menu: TelegramMenuState
    poll: TelegramPollInteraction
    remote: TelegramRemoteControl | None
    subagents: TelegramSubagentViews
    presenter: TelegramEventHandler
    permission_policy: ConfiguredPermissionPolicy
    services: FrontendServices
    localization: Localization
    user_prompts: UserPromptRepository
    diagnostics: DiagnosticSink

    def interactions(self) -> tuple[TelegramPollInteraction, ConfiguredPermissionPolicy]:
        """Return the current chat-owned poll and permission policy"""
        return self.poll, self.permission_policy

    async def connected(self) -> None:
        """Bind handlers only after transport polling has actually started."""
        register_tg_menu(
            bridge=self.bridge,
            state=self.menu,
            services=self.services,
            localization=self.localization,
            subagent_views=self.subagents,
            poll=self.poll,
            remote=self.remote,
            user_prompts=self.user_prompts,
            diagnostics=self.diagnostics,
        )

    def can_switch(self) -> bool:
        """Reject switching while remote interactions or agent work are pending"""
        if self.menu.pending is not None or self.poll.has_pending:
            return False

        return not self.services.background.running()

    async def reset(self) -> None:
        """Finish the previous bot's collaborators and create fresh interaction state"""
        await self.menu.close()
        await self.poll.close()
        await self.subagents.close()

        if self.remote is not None:
            await self.remote.close()

        self.menu = TelegramMenuState(
            runtime=self.services.runtime, projection=self.presenter.projection, diagnostics=self.diagnostics,
        )
        self.poll = TelegramPollInteraction(
            bridge=self.bridge, state=self.menu, localization=self.localization, diagnostics=self.diagnostics,
        )

        if self.remote is not None:
            self.remote = TelegramRemoteControl(
                bridge=self.bridge, state=self.menu, localization=self.localization,
                desktop=self.remote.desktop, diagnostics=self.diagnostics,
            )

        self.subagents = TelegramSubagentViews(
            bridge=self.bridge, localization=self.localization, diagnostics=self.diagnostics,
        )
        self.presenter.on_subagent_run = self.subagents.on_subagent_run

    async def close(self) -> None:
        """Release all owned work, including an incompletely started bridge."""
        self.bridge.on_disconnect = None

        try:
            await self.menu.close()
        finally:
            try:
                await self.poll.close()
            finally:
                try:
                    await self.subagents.close()
                finally:
                    try:
                        if self.remote is not None:
                            await self.remote.close()
                    finally:
                        await self.bridge.stop()


def create_telegram_pool(*, settings: SettingsPort, diagnostics: DiagnosticSink, workdir: str) -> TelegramPoolService:
    """Open the shared pool and migrate configured bot credentials"""
    pool = TelegramPoolService(
        repository=SqliteTelegramPool(directory=BASE_DIR / "telegram"),
        instance_id=uuid4().hex[:12], pid=os.getpid(), workdir=workdir,
    )

    try:
        pool.migrate(
            token=settings.get(key="telegram_bot_token", default=""),
            chat_id=settings.get(key="telegram_chat_id", default=""),
        )
    except ValueError as error:
        diagnostics.record(level="warning", event_name="telegram.pool.migration_failed", message=str(error), values={})

    return pool


async def _run_shell(command: str, *, services: FrontendServices, processes: BackgroundProcessControl) -> ToolResult:
    cwd = str(services.runtime.working_directory)
    job_id = processes.start_background(
        command=command, cwd=cwd, env=shell_environment(working_dir=cwd),
        visible=False, deliver_result=False,
    )
    waiter = asyncio.create_task(coro=asyncio.to_thread(processes.wait_background_result, job_id=job_id))

    try:
        return await asyncio.shield(arg=waiter)
    except asyncio.CancelledError:
        processes.cancel_background(job_id=job_id)
        await waiter
        raise


def create_telegram_frontend(
    *,
    services: FrontendServices,
    diagnostics: DiagnosticSink,
    user_prompts: UserPromptRepository,
    pool: TelegramPoolService | None = None,
    desktop_control: bool = True,
    shell_processes: BackgroundProcessControl | None = None,
) -> TelegramFrontend:
    """Create isolated transport, callbacks, event projection and owned tasks."""
    localization = Localization(settings=services.settings)
    bridge = TelegramBridge(
        services=services, localization=localization, diagnostics=diagnostics, pool=pool,
        read_document=read_telegram_document,
        transcribe_voice=partial(transcribe_audio, settings=services.settings),
        run_shell=partial(_run_shell, services=services, processes=shell_processes) if shell_processes is not None else None,
    )
    projection = TelegramProjection(current_session=lambda: services.runtime.session)
    menu = TelegramMenuState(
        runtime=services.runtime, projection=projection, diagnostics=diagnostics,
    )
    poll = TelegramPollInteraction(
        bridge=bridge, state=menu, localization=localization, diagnostics=diagnostics,
    )
    remote = None

    if desktop_control:
        remote = TelegramRemoteControl(
            bridge=bridge, state=menu, localization=localization,
            desktop=DesktopAdapter(), diagnostics=diagnostics,
        )

    subagents = TelegramSubagentViews(
        bridge=bridge, localization=localization, diagnostics=diagnostics,
    )
    presenter = TelegramEventHandler(
        bridge=bridge, projection=projection, settings=services.settings,
        localization=localization, on_subagent_run=subagents.on_subagent_run,
    )
    permission_policy = ConfiguredPermissionPolicy(
        decision_lookup=services.permissions.get_decision,
        confirmation_policy=TelegramPermissionBroker(bridge=bridge),
    )
    frontend = TelegramFrontend(
        bridge=bridge, menu=menu, poll=poll, remote=remote,
        subagents=subagents, presenter=presenter, permission_policy=permission_policy, services=services,
        localization=localization, user_prompts=user_prompts, diagnostics=diagnostics,
    )
    if desktop_control:
        bridge.on_disconnect = frontend.reset


    bridge.on_connect = frontend.connected
    bridge.can_switch = frontend.can_switch
    return frontend
