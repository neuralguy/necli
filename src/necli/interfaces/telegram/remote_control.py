from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from pathlib import Path

from aiogram.types import Message

from necli.core.models.desktop import DesktopOperationError, DesktopScreenshot
from necli.core.ports.desktop import DesktopControl
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import (
    build_control_keyboard,
    build_main_keyboard,
    control_aliases,
)
from necli.interfaces.telegram.view_helpers import escape_html

_KEY_ALIASES = {
    "alt": "Alt_L",
    "altgr": "ISO_Level3_Shift",
    "backspace": "BackSpace",
    "capslock": "Caps_Lock",
    "control": "Control_L",
    "ctrl": "Control_L",
    "del": "Delete",
    "delete": "Delete",
    "down": "Down",
    "end": "End",
    "enter": "Return",
    "esc": "Escape",
    "home": "Home",
    "ins": "Insert",
    "insert": "Insert",
    "left": "Left",
    "meta": "Super_L",
    "pagedown": "Next",
    "pageup": "Prior",
    "pause": "Pause",
    "pgdn": "Next",
    "pgup": "Prior",
    "print": "Print",
    "printscreen": "Print",
    "return": "Return",
    "right": "Right",
    "shift": "Shift_L",
    "space": "space",
    "super": "Super_L",
    "tab": "Tab",
    "up": "Up",
    "win": "Super_L",
    **{f"f{index}": f"F{index}" for index in range(1, 25)},
}
_MARK_STALE_SECONDS = 300.0
_TYPE_CHAR_DELAY = 0.008


@dataclass
class PendingMark:
    """Store one awaited marked screenshot and its original"""

    button: int
    screenshot: DesktopScreenshot
    armed_at: float
    second_click_delay: float | None


def _is_key_combination(text: str) -> bool:
    """Report whether a text reads as a plus-separated key combination"""
    parts = [part.strip() for part in text.split("+")]

    if len(parts) < 2:
        return False

    return all(part and part.isascii() and part.isalnum() and len(part) <= 12 for part in parts)


class TelegramRemoteControl:
    """Own Telegram remote-control handlers and pending mark state"""

    def __init__(self, *, bridge: TelegramBridge, state, localization, desktop: DesktopControl, diagnostics: DiagnosticSink) -> None:
        """Bind remote-control behavior to its frontend dependencies"""
        self.bridge = bridge
        self.state = state
        self.localization = localization
        self.desktop = desktop
        self.diagnostics = diagnostics
        self._pending: PendingMark | None = None
        self._screen_message_id: int | None = None
        self._control_open = False
        self._thread: int | None = None
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        """Clear the screenshot and pending interaction state"""
        self._pending = None
        self._screen_message_id = None
        self._control_open = False
        self._thread = None

    def _select_thread(self) -> None:
        """Keep screenshot and menu edits in the topic that opened them"""
        if self.bridge.topics is None:
            return

        thread = self.bridge.reply_thread()

        if self._thread != thread:
            self._thread = thread
            self._pending = None
            self._screen_message_id = None
            self._control_open = False

    def register(self) -> None:
        """Register remote-control commands, aliases, and the photo listener"""
        self.bridge.register_command(cmd="/control", handler=self.cmd_control)
        self.bridge.register_command(cmd="/screen", handler=self.cmd_screen)
        self.bridge.register_command(cmd="/lclick", handler=self._click_command(button=1))
        self.bridge.register_command(cmd="/lclick2", handler=self._click_command(button=1, second_click_delay=0.5))
        self.bridge.register_command(cmd="/rclick", handler=self._click_command(button=3))
        self.bridge.register_command(cmd="/type", handler=self.cmd_type)
        self.bridge.register_command(cmd="/control_back", handler=self.cmd_control_back)
        self.bridge.register_button_aliases(aliases=control_aliases())
        self.bridge.register_photo_handler(handler=self.on_photo)

    async def _delete_input(self, *, message: Message | None) -> None:
        """Remove the user message that triggered a desktop command"""
        if message is not None:
            await self.bridge.delete_message(message_id=message.message_id)

    async def _send_error(self, error: Exception) -> None:
        """Report one failed desktop-control action to the chat"""
        await self.bridge.send_immediate(
            text=f"❌ <i>{self.localization.t(key='tgm.rc_error')}: {escape_html(value=str(error))}</i>"
        )

    async def _show_screen(self, *, screenshot: DesktopScreenshot, caption: str = "") -> None:
        """Show a capture in the active screenshot message"""
        message_id = await self.bridge.send_photo(
            image=screenshot.png, caption=caption, message_id=self._screen_message_id,
        )

        if message_id is None:
            raise DesktopOperationError("screen photo could not be sent")

        self._screen_message_id = message_id

    async def _send_screen(self) -> None:
        """Capture and display the current screen"""
        await self._show_screen(screenshot=await asyncio.to_thread(self.desktop.capture))

    async def _begin_click(self, *, button: int, second_click_delay: float | None) -> None:
        """Display a screenshot for marking and arm the pending click"""
        screenshot = await asyncio.to_thread(self.desktop.capture)
        await self._show_screen(screenshot=screenshot, caption=self.localization.t(key="tgm.rc_mark_point"))
        self._pending = PendingMark(
            button=button, screenshot=screenshot, armed_at=time.monotonic(), second_click_delay=second_click_delay,
        )

    def _click_command(self, *, button: int, second_click_delay: float | None = None):
        """Build a Telegram mouse click handler with an optional second click"""
        async def handler(arg, message) -> None:
            """Handle one Telegram click command"""
            await self._delete_input(message=message)

            async with self._lock:
                self._select_thread()
                self._pending = None

                try:
                    await self._begin_click(button=button, second_click_delay=second_click_delay)
                except DesktopOperationError as error:
                    await self._send_error(error=error)

        return handler

    async def cmd_control(self, arg, message) -> None:
        """Open remote control with the current screenshot and controls"""
        await self._delete_input(message=message)

        async with self._lock:
            self._select_thread()
            self._pending = None

            if not self._control_open:
                menu_id = await self.bridge.send_immediate(
                    text=f"<b>{self.localization.t(key='tgm.ctrl_title')}</b>\n\n{self.localization.t(key='tgm.ctrl_hint')}",
                    reply_markup=build_control_keyboard(localization=self.localization, threaded=self.bridge.topics is not None),
                )
                self._control_open = menu_id is not None

            try:
                await self._send_screen()
            except DesktopOperationError as error:
                await self._send_error(error=error)

    async def cmd_screen(self, arg, message) -> None:
        """Refresh the current screenshot"""
        await self._delete_input(message=message)

        async with self._lock:
            self._select_thread()
            self._pending = None

            try:
                await self._send_screen()
            except DesktopOperationError as error:
                await self._send_error(error=error)

    async def cmd_type(self, arg, message) -> None:
        """Type text or a key combination and refresh the screenshot"""
        await self._delete_input(message=message)

        async with self._lock:
            self._select_thread()
            self._pending = None

        text = arg.strip()

        if not text:
            text = await ask_value(
                hint_html=self.localization.t(key="tgm.rc_type_prompt"),
                bridge=self.bridge, state=self.state, localization=self.localization, delete_reply=True,
            )

            if text is None:
                return

        async with self._lock:
            self._select_thread()
            self._pending = None

            try:
                if _is_key_combination(text):
                    await asyncio.to_thread(self.desktop.press_keys, text=text)
                else:
                    await asyncio.to_thread(self.desktop.type_text, text=text)

                await self._send_screen()
            except DesktopOperationError as error:
                await self._send_error(error=error)

    async def cmd_control_back(self, arg, message) -> None:
        """Return to the main controls"""
        await self._delete_input(message=message)

        async with self._lock:
            self._select_thread()

            if self._screen_message_id is not None:
                await self.bridge.delete_message(message_id=self._screen_message_id)

            await self.close()
            await self.bridge.send_immediate(
                text=f"<i>{self.localization.t(key='tgm.rc_back')}</i>",
                reply_markup=build_main_keyboard(localization=self.localization, desktop_control=True, threaded=self.bridge.topics is not None),
            )

    async def on_photo(self, *, path: Path) -> bool:
        """Consume a photo that answers a pending click interaction"""
        if self._pending is None:
            return False

        async with self._lock:
            if self.bridge.topics is not None and self._thread != self.bridge.reply_thread():
                return False

            pending = self._pending
            self._pending = None

            if pending is None:
                return True

            if time.monotonic() - pending.armed_at > _MARK_STALE_SECONDS:
                await self.bridge.send_immediate(text=f"<i>{self.localization.t(key='tgm.rc_stale')}</i>")
                return True

            data = await asyncio.to_thread(path.read_bytes)

            try:
                point = await asyncio.to_thread(self.desktop.locate_mark, original=pending.screenshot, marked_png=data)
            except Exception as error:
                await self._send_error(error=error)
                return True

            if point is None:
                self._pending = pending
                await self.bridge.send_immediate(text=f"<i>{self.localization.t(key='tgm.rc_point_not_found')}</i>")
                return True

            x, y = point

            try:
                await asyncio.to_thread(self.desktop.click, x=x, y=y, button=pending.button)

                if pending.second_click_delay is not None:
                    await asyncio.sleep(delay=pending.second_click_delay)
                    await asyncio.to_thread(self.desktop.click, x=x, y=y, button=pending.button)
            except DesktopOperationError as error:
                await self._send_error(error=error)
                return True

            await asyncio.sleep(delay=3)

            try:
                await self._send_screen()
            except DesktopOperationError as error:
                await self._send_error(error=error)

            return True
