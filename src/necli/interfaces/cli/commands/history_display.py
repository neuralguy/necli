from necli.application.sessions.session import Session
from necli.interfaces.cli.ui.agent.replay import session_history_tail_start
from necli.interfaces.cli.ui.overlays import select_menu
from necli.interfaces.cli.ui.shell import Shell


async def choose_history_start(*, session: Session, shell: Shell) -> int | None:
    """Choose full history, a bounded tail, or no static replay"""
    start = session_history_tail_start(session=session)

    if start == 0:
        return 0

    choice = await select_menu(
        items=[
            {"label": shell.ui.localization.t(key="sh.history_tail")},
            {"label": shell.ui.localization.t(key="sh.history_full")},
            {"label": shell.ui.localization.t(key="sh.history_none")},
            {"separator": True},
        ],
        title=shell.ui.localization.t(key="sh.history_large"),
        current=0,
        shell=shell,
        ui=shell.ui,
    )

    if choice == 1:
        return 0

    if choice == 2:
        return None

    return start
