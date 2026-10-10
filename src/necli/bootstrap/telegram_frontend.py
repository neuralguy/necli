from __future__ import annotations

from dataclasses import dataclass

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.user_prompts import UserPromptRepository
from necli.infrastructure.desktop import DesktopAdapter
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.commands import register_tg_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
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
    remote: TelegramRemoteControl
    subagents: TelegramSubagentViews
    presenter: TelegramEventHandler
    services: FrontendServices
    localization: Localization
    user_prompts: UserPromptRepository
    diagnostics: DiagnosticSink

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

    async def close(self) -> None:
        """Release all owned work, including an incompletely started bridge."""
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
                        await self.remote.close()
                    finally:
                        await self.bridge.stop()


def create_telegram_frontend(
    *,
    services: FrontendServices,
    diagnostics: DiagnosticSink,
    user_prompts: UserPromptRepository,
) -> TelegramFrontend:
    """Create isolated transport, callbacks, event projection and owned tasks."""
    localization = Localization(settings=services.settings)
    bridge = TelegramBridge(services=services, localization=localization, diagnostics=diagnostics)
    projection = TelegramProjection()
    menu = TelegramMenuState(
        runtime=services.runtime,
        projection=projection,
        diagnostics=diagnostics,
    )
    poll = TelegramPollInteraction(
        bridge=bridge,
        state=menu,
        localization=localization,
        diagnostics=diagnostics,
    )
    remote = TelegramRemoteControl(
        bridge=bridge,
        state=menu,
        localization=localization,
        desktop=DesktopAdapter(),
        diagnostics=diagnostics,
    )
    subagents = TelegramSubagentViews(
        bridge=bridge,
        localization=localization,
        diagnostics=diagnostics,
    )
    presenter = TelegramEventHandler(
        bridge=bridge,
        projection=projection,
        settings=services.settings,
        localization=localization,
        on_subagent_run=subagents.on_subagent_run,
    )
    return TelegramFrontend(
        bridge=bridge,
        menu=menu,
        poll=poll,
        remote=remote,
        subagents=subagents,
        presenter=presenter,
        services=services,
        localization=localization,
        user_prompts=user_prompts,
        diagnostics=diagnostics,
    )
