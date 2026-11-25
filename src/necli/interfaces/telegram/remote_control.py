from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from necli.core.models.desktop import DesktopOperationError, DesktopScreenshot
from necli.core.ports.desktop import DesktopControl
from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import build_control_keyboard, build_reply_keyboard, control_aliases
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


RemoteControlError = DesktopOperationError


@dataclass
class PendingMark:
    """Store one awaited marked screenshot and its original"""

    button: int
    screenshot: DesktopScreenshot
    armed_at: float
    second_click_delay: float | None


def _largest_blob(mask):
    """Return the largest connected white region as cell count and bounding box"""
    width, height = mask.size
    pixels = mask.load()
    visited = bytearray(width * height)
    best = None

    for start_y in range(height):
        for start_x in range(width):
            if pixels[start_x, start_y] == 0 or visited[start_y * width + start_x]:
                continue

            stack = [(start_x, start_y)]
            visited[start_y * width + start_x] = 1
            left = right = start_x
            top = bottom = start_y
            count = 0

            while stack:
                x, y = stack.pop()
                count += 1

                if x < left:
                    left = x

                if x > right:
                    right = x

                if y < top:
                    top = y

                if y > bottom:
                    bottom = y

                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        next_x = x + dx
                        next_y = y + dy

                        if (
                            0 <= next_x < width
                            and 0 <= next_y < height
                            and pixels[next_x, next_y] > 0
                            and not visited[next_y * width + next_x]
                        ):
                            visited[next_y * width + next_x] = 1
                            stack.append((next_x, next_y))

            if best is None or count > best[0]:
                best = (count, left, top, right, bottom)

    return best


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
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        """Clear pending interaction state"""
        self._pending = None

    def register(self) -> None:
        """Register remote-control commands, aliases, and the photo listener"""
        self.bridge.register_command(cmd="/control", handler=self.cmd_control)
        self.bridge.register_command(cmd="/screen", handler=self.cmd_screen)
        self.bridge.register_command(cmd="/lclick", handler=self._click_command(button=1))
        self.bridge.register_command(cmd="/lclick2", handler=self._click_command(button=1, second_click_delay=0.5))
        self.bridge.register_command(cmd="/rclick", handler=self._click_command(button=3))
        self.bridge.register_command(cmd="/type", handler=self.cmd_type)
        self.bridge.register_command(cmd="/control_back", handler=self.cmd_control_back)
        self.bridge.register_button_aliases(aliases=control_aliases(localization=self.localization))
        self.bridge.register_photo_handler(handler=self.on_photo)

    def _clear_pending(self) -> None:
        """Clear the active marked screenshot"""
        self._pending = None

    async def _send_error(self, error: Exception) -> None:
        """Report one failed desktop-control action to the chat"""
        await self.bridge.send_immediate(
            text=f"❌ <i>{self.localization.t(key='tgm.rc_error')}: {escape_html(value=str(error))}</i>"
        )

    async def _send_screen(self) -> None:
        """Capture the screen and send it as a photo"""
        screenshot = await asyncio.to_thread(self.desktop.capture)

        if await self.bridge.send_photo(image=screenshot.png) is None:
            raise DesktopOperationError("screen photo could not be sent")

    async def _begin_click(self, *, button: int, second_click_delay: float | None) -> None:
        """Send a screenshot for marking and arm the pending click"""
        screenshot = await asyncio.to_thread(self.desktop.capture)
        self._pending = PendingMark(
            button=button, screenshot=screenshot, armed_at=time.monotonic(), second_click_delay=second_click_delay,
        )

        if await self.bridge.send_photo(image=screenshot.png, caption=self.localization.t(key="tgm.rc_mark_point")) is None:
            self._clear_pending()
            raise DesktopOperationError("screen photo could not be sent")

    def _click_command(self, *, button: int, second_click_delay: float | None = None):
        """Build a Telegram mouse click handler with an optional second click"""
        async def handler(arg, message) -> None:
            """Handle one Telegram click command"""
            self._clear_pending()

            try:
                await self._begin_click(button=button, second_click_delay=second_click_delay)
            except DesktopOperationError as error:
                await self._send_error(error=error)

        return handler

    async def cmd_control(self, arg, message) -> None:
        """Open the remote-control reply keyboard"""
        self._clear_pending()
        await self.bridge.send_immediate(
            text=f"🖥 <b>{self.localization.t(key='tgm.ctrl_title')}</b>\n\n{self.localization.t(key='tgm.ctrl_hint')}",
            reply_markup=build_control_keyboard(localization=self.localization),
        )

    async def cmd_screen(self, arg, message) -> None:
        """Send a full screenshot"""
        try:
            await self._send_screen()
        except DesktopOperationError as error:
            await self._send_error(error=error)

    async def cmd_type(self, arg, message) -> None:
        """Type text or a key combination and send a fresh screenshot"""
        self._clear_pending()
        text = arg.strip()

        if not text:
            text = await ask_value(
                hint_html=self.localization.t(key="tgm.rc_type_prompt"),
                bridge=self.bridge, state=self.state, localization=self.localization,
            )

            if text is None:
                return

        try:
            if _is_key_combination(text):
                await asyncio.to_thread(self.desktop.press_keys, text=text)
            else:
                await asyncio.to_thread(self.desktop.type_text, text=text)
        except DesktopOperationError as error:
            await self._send_error(error=error)
            return

        try:
            await self._send_screen()
        except DesktopOperationError as error:
            await self._send_error(error=error)

    async def cmd_control_back(self, arg, message) -> None:
        """Return to the main reply keyboard"""
        self._clear_pending()
        await self.bridge.send_immediate(
            text=f"<i>{self.localization.t(key='tgm.rc_back')}</i>",
            reply_markup=build_reply_keyboard(localization=self.localization),
        )

    async def on_photo(self, message) -> bool:
        """Consume a photo that answers a pending click interaction"""
        if self._pending is None:
            return False

        async with self._lock:
            pending = self._pending
            self._pending = None

            if pending is None:
                return True

            if time.monotonic() - pending.armed_at > _MARK_STALE_SECONDS:
                await self.bridge.send_immediate(text=f"<i>{self.localization.t(key='tgm.rc_stale')}</i>")
                return True

            data = await self.bridge.download_photo(message=message)

            try:
                point = await asyncio.to_thread(self.desktop.locate_mark, original=pending.screenshot, marked_png=data)
            except Exception as error:
                await self._send_error(error=error)
                return True

            if point is None:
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
