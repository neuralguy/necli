from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import TYPE_CHECKING

from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.commands.menus._style import card_menu, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui import overlays


def _mask_token(token: str) -> str:
    """Mask a bot token for safe terminal display"""

    if not token:
        return "—"

    if len(token) <= 12:
        return token[:4] + "…"

    return token[:6] + "…" + token[-4:]


def _flag(value: bool, *, ui: UiDependencies) -> str:
    """Return the localized on or off label for a boolean setting"""

    if value:
        return ui.localization.t(key="tg.on")

    return ui.localization.t(key="tg.off")


async def _discover_chat_id(
    token: str, *, settings: SettingsPort, shell: Shell, ui: UiDependencies
) -> None:
    """Fetch recent bot updates and offer discovered chats for selection"""
    url = f"https://api.telegram.org/bot{token}/getUpdates"

    def _fetch() -> dict:
        """Fetch and decode one Telegram getUpdates response"""

        with urllib.request.urlopen(url=url, timeout=10) as response:
            text = response.read().decode(encoding="utf-8")

        return json.loads(s=text)

    data = await asyncio.to_thread(_fetch)

    if not data.get("ok"):
        raise RuntimeError(str(data))

    updates = data.get("result", [])

    if not updates:
        return

    seen: dict[int, tuple[str, str]] = {}

    for update in updates:
        message = (
            update.get("message") or update.get("edited_message") or update.get("channel_post")
        )

        if not message:
            continue

        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        title = chat.get("title") or chat.get("username") or chat.get("first_name") or ""

        if chat_id and chat_id not in seen:
            seen[int(chat_id)] = (str(chat.get("type", "?")), str(title))

    if not seen:
        return

    tr = ui.localization.t
    choice = await card_menu(
        shell=shell,
        ui=ui,
        items=[
            {
                "label": str(chat_id),
                "hint": title,
                "badge": chat_type,
                "badge_style": "dim",
            }
            for chat_id, (chat_type, title) in seen.items()
        ],
        title=tr(key="tg.discovered"),
        facts=[tr(key="tg.save_chat_hint")],
    )

    if isinstance(choice, int) and 0 <= choice < len(seen):
        chosen = list(seen)[choice]
        settings.set_value(key="telegram_chat_id", value=str(chosen))


async def _test_send(token: str, chat_id: str, *, bridge, diagnostics: DiagnosticSink) -> None:
    """Send one connectivity test message to the configured chat"""

    try:
        parsed_chat_id = int(chat_id)
    except ValueError:
        diagnostics.record(
            level="warning",
            event_name="telegram.invalid_chat_id",
            message="Invalid Telegram chat id",
            values={"chat_id": chat_id},
        )
        return

    if bridge is None:
        raise RuntimeError("Telegram transport has not been composed")
    await bridge.test_send(
        token=token,
        chat_id=parsed_chat_id,
        text="<b>API</b>: connectivity test ✅",
    )


async def telegram_interactive(
    *, bridge, settings: SettingsPort, shell: Shell, ui: UiDependencies, diagnostics: DiagnosticSink
) -> bool | None:
    """Open Telegram bridge configuration and return an enablement change"""
    toggled: bool | None = None
    tr = ui.localization.t

    while True:
        token = settings.get(key="telegram_bot_token", default="")
        chat_id = settings.get(key="telegram_chat_id", default="")
        enabled = settings.get(key="telegram_enabled", default=False)
        running = bridge is not None and bridge.is_running
        silent_mode = settings.get(key="telegram_silent_mode", default=False)
        show_thinking = settings.get(key="telegram_show_thinking", default=False)
        tool_io = settings.get(key="telegram_tool_io", default=True)
        assistant_header = settings.get(key="telegram_assistant_header", default=False)
        approve = settings.get(key="telegram_approve", default=False)

        if chat_id:
            chat_badge = chat_id
        else:
            chat_badge = "—"

        if enabled:
            toggle_label = tr(key="tg.disable")
            toggle_icon = "●"
            toggle_style = "success"
            status = tr(key="tg.on")
            status_style = "success"
        else:
            toggle_label = tr(key="tg.enable")
            toggle_icon = "○"
            toggle_style = "muted"
            status = tr(key="tg.off")
            status_style = "muted"

        if running:
            running_label = tr(key="tg.bot_running")
        else:
            running_label = tr(key="tg.bot_stopped")

        if silent_mode:
            silent_mode_style = "success"
        else:
            silent_mode_style = "dim"

        if show_thinking:
            show_thinking_style = "success"
        else:
            show_thinking_style = "dim"

        if tool_io:
            tool_io_style = "success"
        else:
            tool_io_style = "dim"

        if assistant_header:
            assistant_header_style = "success"
        else:
            assistant_header_style = "dim"

        if approve:
            approve_style = "success"
        else:
            approve_style = "dim"

        items = [
            {
                "label": toggle_label,
                "hint": tr(key="tg.enable_hint"),
                "icon": toggle_icon,
                "icon_style": toggle_style,
            },
            {
                "label": tr(key="tg.set_token"),
                "hint": tr(key="tg.set_token_hint"),
                "badge": _mask_token(token=token),
                "badge_style": "dim",
            },
            {
                "label": tr(key="tg.set_chat"),
                "hint": tr(key="tg.set_chat_hint"),
                "badge": chat_badge,
                "badge_style": "dim",
            },
            {
                "label": tr(key="tg.discover"),
                "hint": tr(key="tg.discover_hint"),
            },
            {
                "label": tr(key="tg.test_send"),
                "hint": tr(key="tg.test_send_hint"),
            },
            {
                "label": tr(key="tg.silent_mode"),
                "hint": tr(key="tg.silent_mode_hint"),
                "badge": _flag(value=silent_mode, ui=ui),
                "badge_style": silent_mode_style,
            },
            {
                "label": tr(key="tg.show_thinking"),
                "hint": tr(key="tg.show_thinking_hint"),
                "badge": _flag(value=show_thinking, ui=ui),
                "badge_style": show_thinking_style,
            },
            {
                "label": tr(key="tg.tool_io"),
                "hint": tr(key="tg.tool_io_hint"),
                "badge": _flag(value=tool_io, ui=ui),
                "badge_style": tool_io_style,
            },
            {
                "label": tr(key="tg.assistant_header"),
                "hint": tr(key="tg.assistant_header_hint"),
                "badge": _flag(value=assistant_header, ui=ui),
                "badge_style": assistant_header_style,
            },
            {
                "label": tr(key="tg.approve"),
                "hint": tr(key="tg.approve_hint"),
                "badge": _flag(value=approve, ui=ui),
                "badge_style": approve_style,
            },
        ]
        choice = await card_menu(
            shell=shell,
            ui=ui,
            items=items,
            title=tr(key="tg.title"),
            status=status,
            status_style=status_style,
            facts=[
                facts_line(
                    tr(key="tg.header"),
                    running_label,
                    f"{tr(key='tg.token_label')} {_mask_token(token=token)}",
                    f"{tr(key='tg.chat_id_label')} {chat_badge}",
                )
            ],
        )

        if choice is None:
            return toggled

        if choice == 0:
            toggled = not enabled
            settings.set_value(key="telegram_enabled", value=toggled)
            continue

        if choice == 1:
            new_token = await overlays.ask_text(
                shell=shell,
                ui=ui,
                label=f"{tr(key='tg.field_token')}:",
                password=True,
            )

            if new_token:
                settings.set_value(key="telegram_bot_token", value=new_token)

            continue

        if choice == 2:
            new_chat = await overlays.ask_text(
                shell=shell,
                ui=ui,
                label=(f"{tr(key='tg.field_chat')} ({tr(key='tg.field_chat_hint')}):"),
            )

            if new_chat:
                settings.set_value(key="telegram_chat_id", value=new_chat)

            continue

        if choice == 3:
            if token:
                await _discover_chat_id(token=token, settings=settings, shell=shell, ui=ui)

            continue

        if choice == 4:
            if token and chat_id:
                await _test_send(
                    token=token, chat_id=chat_id, bridge=bridge, diagnostics=diagnostics
                )

            continue

        if choice == 5:
            if bridge is not None:
                await bridge.set_silent_mode(enabled=not silent_mode)
            else:
                settings.set_value(key="telegram_silent_mode", value=not silent_mode)
            continue

        if choice == 6:
            settings.set_value(key="telegram_show_thinking", value=not show_thinking)
            continue

        if choice == 7:
            settings.set_value(key="telegram_tool_io", value=not tool_io)
            continue

        if choice == 8:
            settings.set_value(key="telegram_assistant_header", value=not assistant_header)
            continue

        if choice == 9:
            settings.set_value(key="telegram_approve", value=not approve)
            continue
