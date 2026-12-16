import asyncio
import secrets
from datetime import date, datetime
from pathlib import Path

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.shared.formatting import format_tokens
from necli.interfaces.shared.localization import Localization
from necli.interfaces.shared.time import format_local
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import build_inline_keyboard, topic_link
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.status import queue_telegram_action
from necli.interfaces.telegram.view_helpers import clip, escape_html

_PAGE_SIZE = 8


def _session_page(*, state: TelegramMenuState, page: int, services: FrontendServices, localization: Localization):
    """Render search controls and one page of matching saved sessions"""
    prefix = f"sessions:{state.session_generation}"
    rows = [
        [(localization.t(key="tgm.sessions_search_title"), f"{prefix}:title:0"),
         (localization.t(key="tgm.sessions_search_date"), f"{prefix}:date:0")],
    ]
    pinned = services.pinned.get_pinned()
    current_id = services.runtime.session.id
    query = state.session_title_query.casefold()
    matching = [
        (index, entry) for index, entry in enumerate(state.session_entries)
        if query in entry["title"].casefold()
        and (state.session_date is None or datetime.fromtimestamp(entry["updated_at"]).date() == state.session_date)
    ]
    matching.sort(key=lambda item: item[1]["id"] not in pinned)
    pages = max(1, (len(matching) + _PAGE_SIZE - 1) // _PAGE_SIZE)
    page = min(page, pages - 1)
    start = page * _PAGE_SIZE
    text = localization.t(key="tgm.sessions_page", page=page + 1, pages=pages)

    if state.session_title_query or state.session_date is not None:
        filters = [state.session_title_query]

        if state.session_date is not None:
            filters.append(state.session_date.isoformat())

        text += f"\n{escape_html(value=clip(text=' · '.join(filter(None, filters)), limit=200))}"
        rows.append([(localization.t(key="tgm.sessions_clear"), f"{prefix}:clear:0")])

    if not matching:
        text += f"\n{localization.t(key='tgm.sessions_no_matches')}"

    for index, entry in matching[start:start + _PAGE_SIZE]:
        session_id = entry["id"]
        marker = "💬"

        if session_id in pinned:
            marker = "📌"

        if session_id == current_id:
            marker += " ✓"

        title = clip(text=entry["title"], limit=56)
        rows.append([(f"{marker} {title}", f"{prefix}:open:{index}")])

    navigation = []

    if page > 0:
        navigation.append((localization.t(key="tgm.prev"), f"{prefix}:page:{page - 1}"))

    if page + 1 < pages:
        navigation.append((localization.t(key="tgm.next"), f"{prefix}:page:{page + 1}"))

    if navigation:
        rows.append(navigation)

    state.session_page = page
    return text, build_inline_keyboard(rows=rows)


def _session_statistics(*, session_id: str, services: FrontendServices, localization: Localization) -> str | None:
    """Read totals from the selected archive without changing the active session"""
    session = services.sessions.load(session_id=session_id)

    if session is None:
        return None

    return localization.t(
        key="tgm.session_statistics", updated=format_local(ts=session.updated_at),
        turns=session.message_count, tokens=format_tokens(tokens=session.total_tokens + session.subagent_input_tokens + session.subagent_output_tokens),
        cost=f"{session.total_cost:.4f}",
    )


def _session_details(*, bridge: TelegramBridge, state: TelegramMenuState, index: int, statistics: str, services: FrontendServices, localization: Localization):
    """Offer actions and show statistics for the selected session"""
    entry = state.session_entries[index]
    prefix = f"sessions:{state.session_generation}"
    pin_key = "tgm.session_pin"

    if entry["id"] in services.pinned.get_pinned():
        pin_key = "tgm.session_unpin"

    title = escape_html(value=clip(text=entry["title"], limit=200))
    key = "tgm.session_continue"
    thread = None

    if bridge.topics is not None:
        key = "tgm.topic_open"
        thread = bridge.topics.find(session_id=entry["id"])

    rows = [[(localization.t(key=pin_key), f"{prefix}:pin:{index}"), (localization.t(key=key), f"{prefix}:continue:{index}")]]

    if thread:
        rows.append([(localization.t(key="tgm.topic_delete"), f"{prefix}:delete:{index}")])

    rows.append([(localization.t(key="tgm.back"), f"{prefix}:page:{state.session_page}")])
    return f"<b>{title}</b>\n\n{statistics}", build_inline_keyboard(rows=rows)


async def show_sessions(*, bridge: TelegramBridge, state: TelegramMenuState, services: FrontendServices, localization: Localization) -> None:
    """Open a fresh catalog of saved conversations in this run's workspace"""
    generation = secrets.token_hex(8)
    state.session_generation = generation
    state.session_entries.clear()
    state.session_title_query = ""
    state.session_date = None
    saved = await asyncio.to_thread(services.sessions.list_sessions, limit=0, fast=True)

    if state.session_generation != generation:
        return

    workdir = services.runtime.working_directory.resolve()
    state.session_entries = [
        {"id": entry["id"], "title": entry["title"] or entry["id"], "updated_at": entry["updated_at"]}
        for entry in saved
        if entry["working_dir"] and Path(entry["working_dir"]).resolve() == workdir
    ]

    if not state.session_entries:
        await bridge.send_immediate(text=localization.t(key="tgm.sessions_empty"))
        return

    text, keyboard = _session_page(state=state, page=0, services=services, localization=localization)
    await bridge.send_immediate(text=text, reply_markup=keyboard)


async def _search_sessions(*, action: str, generation: str, bridge: TelegramBridge, state: TelegramMenuState, services: FrontendServices, localization: Localization) -> None:
    """Read a title fragment or local activity date and send the filtered catalog"""
    while state.session_generation == generation:
        value = await ask_value(hint_html=localization.t(key=f"tgm.sessions_{action}_prompt"), bridge=bridge, state=state, localization=localization)

        if not value or state.session_generation != generation:
            return

        if action == "title":
            state.session_title_query = value
        else:
            try:
                selected_date = date.fromisoformat(value)

                if selected_date.isoformat() != value:
                    raise ValueError("Expected an ISO calendar date")

                state.session_date = selected_date
            except ValueError:
                await bridge.send_immediate(text=localization.t(key="tgm.sessions_date_invalid"))
                continue

        state.session_generation = secrets.token_hex(8)
        text, keyboard = _session_page(state=state, page=0, services=services, localization=localization)
        await bridge.send_immediate(text=text, reply_markup=keyboard)
        return


async def handle_session_callback(*, data: str, cb, bridge: TelegramBridge, state: TelegramMenuState, services: FrontendServices, localization: Localization) -> None:
    """Dispatch actions tied to the current catalog snapshot"""
    parts = data.split(":")

    if len(parts) != 4 or not parts[1] or parts[1] != state.session_generation or not parts[3].isascii() or not parts[3].isdigit():
        await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
        return

    _, _, action, number = parts
    index = int(number)

    if action in ("title", "date"):
        state.spawn(coro=_search_sessions(action=action, generation=state.session_generation, bridge=bridge, state=state, services=services, localization=localization))
        await bridge.answer_callback(callback_query=cb)
        return

    if action in ("page", "clear"):
        if action == "clear":
            state.session_title_query = ""
            state.session_date = None

        text, keyboard = _session_page(state=state, page=index, services=services, localization=localization)
    elif index < len(state.session_entries) and action in ("open", "pin", "continue", "delete", "remove"):
        session_id = state.session_entries[index]["id"]

        topics = bridge.topics
        title = state.session_entries[index]["title"]

        if action in ("delete", "remove"):
            if topics is None:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            thread = topics.find(session_id=session_id)
            prefix = f"sessions:{state.session_generation}"

            if not thread:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            if action == "delete":
                state.topic_confirmation = (state.session_generation, session_id, thread, cb.message.message_id)
                text = localization.t(key="tgm.topic_confirm", title=escape_html(value=clip(text=title, limit=200)))
                keyboard = build_inline_keyboard(rows=[[
                    (localization.t(key="tgm.topic_delete"), f"{prefix}:remove:{index}"),
                    (localization.t(key="tgm.back"), f"{prefix}:open:{index}"),
                ]])
            else:
                if state.topic_confirmation != (state.session_generation, session_id, thread, cb.message.message_id):
                    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                    return

                if bridge.topic_busy():
                    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.topic_busy"), show_alert=True)
                    return

                state.topic_confirmation = None

                if await topics.delete(session_id=session_id, thread=thread, busy=bridge.topic_busy, reset_active=bridge.reset_active_topic):
                    await bridge.answer_callback(callback_query=cb)
                    state.session_generation = ""
                    state.session_entries.clear()

                    if topics.thread.get() != thread:
                        await bridge.edit_inline_message(callback_query=cb, text=localization.t(key="tgm.topic_deleted"), reply_markup=None)
                else:
                    await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.topic_busy"), show_alert=True)

                return
        elif action == "continue" and topics is not None:
            await bridge.answer_callback(callback_query=cb)
            url = await topics.open(title=title, session_id=session_id)
            await bridge.edit_inline_message(callback_query=cb, text=escape_html(value=clip(text=title, limit=200)), reply_markup=topic_link(url=url, localization=localization))
            return
        elif action == "continue":
            queue_telegram_action(action=f"switch_session:{session_id}", bridge=bridge)
            state.session_generation = ""
            state.session_entries.clear()
            text = localization.t(key="tgm.session_selected")
            keyboard = None
        else:
            statistics = await asyncio.to_thread(_session_statistics, session_id=session_id, services=services, localization=localization)

            if parts[1] != state.session_generation or statistics is None:
                await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
                return

            if action == "pin":
                services.pinned.toggle(sid=session_id)

            state.topic_confirmation = None
            text, keyboard = _session_details(bridge=bridge, state=state, index=index, statistics=statistics, services=services, localization=localization)
    else:
        await bridge.answer_callback(callback_query=cb, text=localization.t(key="tgm.stale_menu"), show_alert=True)
        return

    await bridge.answer_callback(callback_query=cb)
    await bridge.edit_inline_message(callback_query=cb, text=text, reply_markup=keyboard)
