import asyncio
from typing import Literal

from necli.application.frontend.session_service import FrontendSessionService
from necli.application.sessions.service import SessionService
from necli.interfaces.cli.ui.configuration.i18n import t
from necli.interfaces.cli.ui.menu import select_menu as select_direct
from necli.interfaces.cli.ui.overlays import select_menu
from necli.interfaces.cli.ui.shell import Shell


async def choose_history_start(
    *, sessions: FrontendSessionService | SessionService, session_id: str, shell: Shell | None = None,
) -> int | None | Literal["tail"]:
    """Choose replay scope from storage metadata before loading session contents"""
    size = await asyncio.to_thread(sessions.history_size, session_id=session_id)

    if size <= 1_000_000:
        return 0

    localize = t

    if shell is not None:
        localize = shell.ui.localization.t

    items = [
        {"label": localize(key="sh.history_tail")},
        {"label": localize(key="sh.history_full")},
        {"label": localize(key="sh.history_none")},
    ]
    title = localize(key="sh.history_large")

    if shell is None:
        choice = select_direct(items=items, title=title, current=0)
    else:
        choice = await select_menu(items=items, title=title, current=0, shell=shell, ui=shell.ui)

    if choice == 1:
        return 0

    if choice == 2:
        return None

    return "tail"
