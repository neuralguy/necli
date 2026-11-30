from __future__ import annotations

import asyncio
import json
import urllib.request
from typing import TYPE_CHECKING

from rich.text import Text

from necli.core.models.telegram import TelegramBot, TelegramPoolEntry
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.settings import SettingsPort
from necli.interfaces.cli.commands.menus._style import CardMenu, card_menu, confirm_delete
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


def _mask_token(token: str) -> str:
    """Mask a bot token for safe terminal display"""

    if len(token) <= 12:
        return token[:4] + "…"

    return token[:6] + "…" + token[-4:]


def _entry_item(*, entry: TelegramPoolEntry, bridge, ui: UiDependencies) -> dict:
    """Present live ownership without exposing bot credentials"""
    tr = ui.localization.t
    badge = tr(key="tg.pool_free")
    style = "success"
    owner_hint = ""
    separator = ui.settings.get(key="symbols.separator")

    if entry.occupied:
        badge = tr(key="tg.pool_other")
        style = "warning"

        if entry.owner is not None:
            owner_hint = (
                f"{separator}{entry.owner.instance_id}{separator}"
                f"PID {entry.owner.pid}{separator}{entry.owner.workdir}"
            )

            if entry.owner.instance_id == bridge.pool.instance_id:
                badge = tr(key="tg.pool_this")
                style = "info"

            badge = f"{badge}{separator}{tr(key=f'tg.pool_{entry.owner.state}')}"
    elif entry.bot.chat_id is None:
        badge = tr(key="tg.pool_unconfigured")
        style = "dim"

    return {
        "id": entry.bot.bot_id, "label": entry.bot.name,
        "hint": f"ID {entry.bot.bot_id}{separator}Chat {entry.bot.chat_id}{owner_hint}",
        "badge": badge, "badge_style": style,
    }


class TelegramPoolMenu(CardMenu):
    """Refresh a shared bot catalog while preserving the selected identity"""

    def __init__(self, *, bridge, shell: Shell, ui: UiDependencies) -> None:
        """Bind the live pool and initialize the first catalog snapshot"""
        self.bridge = bridge
        self._revision = 0
        super().__init__(items=self._pool_items(ui=ui), shell=shell, ui=ui, title=ui.localization.t(key="tg.pool_title"), framed=True)
        self.shell = shell
        separator = ui.settings.get(key="symbols.separator")
        self.facts = [
            f"{ui.localization.t(key='tg.pool_instance')}: {bridge.pool.instance_id}"
            f"{separator}PID {bridge.pool.pid}{separator}{bridge.pool.workdir}"
        ]
        self._set_status()

    def _pool_items(self, *, ui: UiDependencies) -> list[dict]:
        """Build actions and bot rows from a fresh shared snapshot"""
        toggle = "tg.enable"

        if self.bridge.enabled:
            toggle = "tg.disable"

        return [
            {"id": "toggle", "label": ui.localization.t(key=toggle), "hint": ui.localization.t(key="tg.pool_toggle_hint")},
            {"id": "claim", "label": ui.localization.t(key="tg.pool_claim")},
            {"id": "add", "label": ui.localization.t(key="tg.pool_add")},
            {"id": "delivery", "label": ui.localization.t(key="tg.pool_delivery")},
            *[_entry_item(entry=entry, bridge=self.bridge, ui=ui) for entry in self.bridge.pool.list_bots()],
        ]

    def _set_status(self) -> None:
        """Show this instance's connection even when no bot is assigned"""
        self.status = self.bridge.pool_status

        if self.status.startswith("tg."):
            self.status = self.ui.localization.t(key=self.status)

    def version(self) -> tuple:
        """Include ownership updates in the render cache key"""
        return (*super().version(), self._revision)

    async def refresh(self) -> None:
        """Read external changes until the overlay is closed"""

        while True:
            await asyncio.sleep(delay=1)
            items = self._pool_items(ui=self.ui)
            old_status = self.status
            self._set_status()

            if items == self._all_items and old_status == self.status:
                continue

            selected_id = None

            if self.items:
                selected_id = self.items[self.selected]["id"]

            self._all_items = items
            self.on_text_changed(text=self.text)

            for index, item in enumerate(self.items):
                if item["id"] == selected_id:
                    self.selected = index
                    break

            self._revision += 1
            self.invalidate()

    async def choose(self) -> str | int | None:
        """Run the overlay and finish its refresh task on every exit path"""
        task = asyncio.create_task(coro=self.refresh(), name="telegram-pool-menu")
        choice = None

        try:
            choice = await self.shell.run_overlay(overlay=self)
        finally:
            task.cancel()

            try:
                await task
            except asyncio.CancelledError:
                pass

        if choice is not None:
            return self._all_items[choice]["id"]

        return None


async def _discover_chat_id(token: str, *, shell: Shell, ui: UiDependencies) -> int | None:
    """Select a chat while the caller holds an idle bot reservation"""

    def fetch() -> dict:
        """Fetch recent Telegram updates without running a polling dispatcher"""

        with urllib.request.urlopen(url=f"https://api.telegram.org/bot{token}/getUpdates", timeout=10) as response:
            return json.loads(s=response.read().decode(encoding="utf-8"))

    data = await asyncio.to_thread(fetch)

    if not data.get("ok"):
        raise RuntimeError("Telegram chat discovery failed")

    chats = {}

    for update in data.get("result", []):
        message = update.get("message") or update.get("edited_message") or update.get("channel_post")

        if not message:
            continue

        chat = message["chat"]
        chats[chat["id"]] = str(chat.get("title") or chat.get("username") or chat.get("first_name") or "")

    if not chats:
        shell.print_block(renderable=Text(ui.localization.t(key="tg.no_updates")))
        return None

    choice = await card_menu(
        shell=shell, ui=ui, title=ui.localization.t(key="tg.discovered"),
        items=[{"label": str(chat_id), "hint": title} for chat_id, title in chats.items()],
    )

    if isinstance(choice, int) and 0 <= choice < len(chats):
        return list(chats)[choice]

    return None


async def _edit_bot(*, bot: TelegramBot | None, bridge, shell: Shell, ui: UiDependencies) -> None:
    """Collect catalog credentials and save only an unowned bot"""
    token = await overlays.ask_text(shell=shell, ui=ui, label=ui.localization.t(key="tg.field_token"), password=True)

    if not token:
        if bot is None:
            return

        token = bot.token

    name = await overlays.ask_text(shell=shell, ui=ui, label=ui.localization.t(key="tg.pool_name"))

    if not name:
        if bot is None:
            name = token.partition(":")[0]
        else:
            name = bot.name

    chat_id = await overlays.ask_text(shell=shell, ui=ui, label=ui.localization.t(key="tg.field_chat"))

    if not chat_id:
        chat_id = ""

        if bot is not None and bot.chat_id is not None:
            chat_id = str(bot.chat_id)

    if bot is not None and token.partition(":")[0] != str(bot.bot_id):
        raise ValueError(ui.localization.t(key="tg.pool_identity"))

    bridge.pool.save(token=token, name=name, chat_id=chat_id)


async def _bot_menu(*, bot_id: int, bridge, shell: Shell, ui: UiDependencies) -> None:
    """Offer bot actions while rechecking ownership at execution time"""
    entry = next((entry for entry in bridge.pool.list_bots() if entry.bot.bot_id == bot_id), None)

    if entry is None:
        return

    bot = entry.bot
    separator = ui.settings.get(key="symbols.separator")
    choice = await card_menu(
        shell=shell, ui=ui, title=bot.name,
        facts=[
            f"ID {bot.bot_id}{separator}Chat {bot.chat_id}"
            f"{separator}{ui.localization.t(key='tg.token_label')} "
            f"{_mask_token(token=bot.token)}"
        ],
        items=[
            {"label": ui.localization.t(key="tg.pool_switch"), "skip": entry.occupied and bot_id != bridge.active_bot_id},
            {"label": ui.localization.t(key="tg.pool_edit"), "skip": entry.occupied},
            {"label": ui.localization.t(key="tg.discover"), "skip": entry.occupied},
            {"label": ui.localization.t(key="tg.test_send"), "skip": entry.occupied and bot_id != bridge.active_bot_id},
            {"label": ui.localization.t(key="tg.pool_delete"), "skip": entry.occupied},
        ],
    )

    if choice == 0:
        started, info = await bridge.connect_pool(bot_id=bot_id)

        if not started:
            raise RuntimeError(info)

        bridge.enabled = True
        bridge.services.settings.set_value(key="telegram_enabled", value=True)
    elif choice == 1:
        await _edit_bot(bot=bot, bridge=bridge, shell=shell, ui=ui)
    elif choice == 2:
        lease = bridge.pool.acquire(bot_id=bot_id)

        if lease is None:
            raise RuntimeError(ui.localization.t(key="tg.pool_other"))

        try:
            chat_id = await _discover_chat_id(token=lease.bot.token, shell=shell, ui=ui)

            if chat_id is not None:
                lease.set_chat_id(chat_id=chat_id)
        finally:
            lease.release()
    elif choice == 3:
        lease = None

        if bot_id != bridge.active_bot_id:
            lease = bridge.pool.acquire(bot_id=bot_id)

            if lease is None:
                raise RuntimeError(ui.localization.t(key="tg.pool_other"))

            bot = lease.bot

        try:
            if bot.chat_id is None:
                raise ValueError(ui.localization.t(key="tg.token_and_chat_required"))

            sent, info = await bridge.test_send(token=bot.token, chat_id=bot.chat_id, text="<b>Connectivity test</b>")

            if not sent:
                raise RuntimeError(info)

            shell.print_block(renderable=Text(ui.localization.t(key="tg.sent")))
        finally:
            if lease is not None:
                lease.release()
    elif choice == 4:
        if await confirm_delete(question=bot.name, shell=shell, ui=ui):
            bridge.pool.delete(bot_id=bot_id)


async def _delivery_menu(*, bridge, settings: SettingsPort, shell: Shell, ui: UiDependencies) -> None:
    """Keep existing event mirroring options separate from the shared bot catalog"""
    options = [
        ("silent_mode", False), ("show_thinking", False), ("tool_io", True),
        ("assistant_header", False), ("approve", False),
    ]
    items = []

    for name, default in options:
        value = settings.get(key=f"telegram_{name}", default=default)
        badge = ui.localization.t(key="tg.off")

        if value:
            badge = ui.localization.t(key="tg.on")

        items.append({"label": ui.localization.t(key=f"tg.{name}"), "hint": ui.localization.t(key=f"tg.{name}_hint"), "badge": badge})

    choice = await card_menu(shell=shell, ui=ui, title=ui.localization.t(key="tg.pool_delivery"), items=items)

    if choice is not None:
        name, default = options[choice]
        enabled = not settings.get(key=f"telegram_{name}", default=default)

        if name == "silent_mode":
            await bridge.set_silent_mode(enabled=enabled)
        else:
            settings.set_value(key=f"telegram_{name}", value=enabled)


async def telegram_interactive(*, bridge, settings: SettingsPort, shell: Shell, ui: UiDependencies, diagnostics: DiagnosticSink) -> None:
    """Manage the shared pool and apply bot changes to this terminal immediately"""

    if bridge is None:
        shell.print_block(renderable=Text(ui.localization.t(key="tg.pool_unavailable"), style=t(role="warning", settings=ui.settings)))
        return

    selected_id = None

    while True:
        try:
            menu = TelegramPoolMenu(bridge=bridge, shell=shell, ui=ui)

            for index, item in enumerate(menu.items):
                if item["id"] == selected_id:
                    menu.selected = index
                    break

            choice = await menu.choose()

            if choice is None:
                return

            selected_id = choice

            if choice == "toggle":
                started, info = await bridge.set_enabled(enabled=not bridge.enabled)

                if not started:
                    shell.print_block(renderable=Text(info, style=t(role="warning", settings=ui.settings)))
            elif choice == "claim":
                started, info = await bridge.set_enabled(enabled=True)

                if not started:
                    shell.print_block(renderable=Text(info, style=t(role="warning", settings=ui.settings)))
            elif choice == "add":
                await _edit_bot(bot=None, bridge=bridge, shell=shell, ui=ui)
            elif choice == "delivery":
                await _delivery_menu(bridge=bridge, settings=settings, shell=shell, ui=ui)
            else:
                await _bot_menu(bot_id=choice, bridge=bridge, shell=shell, ui=ui)
        except Exception as error:
            diagnostics.record(level="warning", event_name="telegram.pool.action_failed", message=type(error).__name__, values={})
            shell.print_block(renderable=Text(f"{ui.localization.t(key='tg.pool_error')}: {error}", style=t(role="error", settings=ui.settings)))
