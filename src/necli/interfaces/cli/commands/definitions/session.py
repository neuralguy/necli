import asyncio

from rich.text import Text

from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.ui.clipboard_copy import copy_to_clipboard
from necli.interfaces.cli.ui.configuration.i18n import get_lang
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.menu import select_session_menu
from necli.interfaces.shared.session_export import build_export_markdown


async def new(context: CommandContext) -> SlashResult:
    """Request creation of a new chat"""
    return SlashResult(do_new=True)


async def branch(context: CommandContext) -> SlashResult:
    """Request a branch only when session history exists"""
    return SlashResult(do_branch=context.session.message_count > 0)


async def reflect(context: CommandContext) -> SlashResult:
    """Request a reflection turn only when session history exists"""
    return SlashResult(do_reflect=context.session.message_count > 0)


async def compress(context: CommandContext) -> SlashResult:
    """Request compression only when session history exists"""
    return SlashResult(do_compress=context.session.message_count > 0)


async def sessions(context: CommandContext) -> SlashResult:
    """Open the saved-session picker and return a selection"""
    saved = await asyncio.to_thread(context.services.sessions.list_sessions, limit=0, fast=True)

    if not saved:
        return SlashResult()

    choice = await select_session_menu(
        sessions=saved, current_id=context.session.id, shell=context.shell,
        ui=context.shell.ui, pinned=context.services.pinned,
        working_dir=context.session.working_dir, service=context.services.sessions,
        current_session=context.session,
    )

    if choice == -1:
        return SlashResult(do_new=True, delete_current=True)

    if choice is None or saved[choice]["id"] == context.session.id:
        return SlashResult()

    return SlashResult(switch_session=saved[choice]["id"])


async def export(context: CommandContext) -> SlashResult:
    """Copy the session transcript as Markdown"""
    if context.session.message_count == 0:
        return SlashResult()

    error = copy_to_clipboard(text=build_export_markdown(session=context.session, language=get_lang()))

    if error:
        context.shell.show_notice(renderable=Text(
            text=f"{context.shell.ui.settings.get(key='symbols.error')} {tr(key='export.failed', err=error)}",
            style=theme_color(role="error"),
        ))
        return SlashResult()

    context.shell.show_notice(renderable=Text(
        text=f"{context.shell.ui.settings.get(key='symbols.done')} {tr(key='export.saved')}",
        style=theme_color(role="success"),
    ))
    return SlashResult()


async def copy(context: CommandContext) -> SlashResult:
    """Copy the requested number of recent assistant messages"""
    count = 1

    if context.rest.strip().isdigit():
        count = max(int(context.rest), 1)

    messages = [message for message in context.session.messages if message.role == "assistant"]

    if messages:
        selected = messages[-count:]
        payload = selected[0].content or ""

        if len(selected) > 1:
            payload = "\n\n---\n\n".join(message.content or "" for message in selected)

        copy_to_clipboard(text=payload)

    return SlashResult()
