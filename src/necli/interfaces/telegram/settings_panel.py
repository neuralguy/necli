from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from functools import partial
from math import ceil

from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.input import ask_value
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.menu_helpers import show_inline_menu
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import clip, escape_html

Action = Callable[[], Awaitable[None]]
Button = tuple[str, str | Action]


async def run_settings_action(*, key: str, action: Action, bridge: TelegramBridge, localization: Localization, state: TelegramMenuState) -> None:
    """Run a menu action off the callback dispatcher and report errors in chat"""
    try:
        await action()
    except Exception as error:
        state.diagnostics.record(level="WARNING", event_name="telegram_settings_action_failed", message=str(error), values={"exception": error})
        await bridge.send_immediate(text=escape_html(value=f"{localization.t(key='common.error')}: {error}"))
    finally:
        state.settings_running.discard(key)


class SettingsPanel:
    """Render inline settings with short callbacks bound to their visible entries"""

    def __init__(self, *, cb, bridge: TelegramBridge, state: TelegramMenuState, localization: Localization) -> None:
        """Keep the current message and the owning menu state"""
        self._callback = ContextVar("settings_callback", default=cb)
        self.bridge = bridge
        self.state = state
        self.localization = localization
        self.t = localization.t
        self._actions: dict[str, Callable[..., Awaitable[None]]] = {}
        self.state.settings_actions = self._actions

    def status(self, *, enabled: bool) -> str:
        """Return a localized status for a switch"""
        if enabled:
            return self.t(key="tgm.on")

        return self.t(key="tgm.off")

    async def _run_action(self, *, action: Action, cb) -> None:
        """Target the message containing the button that started this action"""
        token = self._callback.set(cb)

        try:
            await action()
        finally:
            self._callback.reset(token)

    async def show(self, *, title: str, buttons: Sequence[Button], back: str | Action, detail: str = "", page: int = 0, layout: Callable[..., Awaitable[None]] | None = None) -> None:
        """Render the screen and bind only the current page's callbacks"""
        if self.state.settings_actions is not self._actions:
            return

        generation = secrets.token_hex(8)
        callbacks: dict[str, Callable[..., Awaitable[None]]] = {}

        def bind(button: Button) -> tuple[str, str]:
            """Assign an opaque identifier when the action is bound to this screen"""
            label, action = button

            if callable(action):
                key = f"cfg:{generation}:{len(callbacks)}"
                callbacks[key] = partial(self._run_action, action=action)
            else:
                key = action

            return clip(text=label, limit=64), key

        page_size = 10
        pages = max(1, ceil(len(buttons) / page_size))
        page = min(max(0, page), pages - 1)
        rows = [[bind(button)] for button in buttons[page * page_size:(page + 1) * page_size]]
        caption = f"<b>{escape_html(value=title)}</b>"

        if detail:
            caption += f"\n\n{escape_html(value=clip(text=detail, limit=3000))}"

        if pages > 1:
            render = partial(self.show, title=title, buttons=buttons, back=back, detail=detail, layout=layout)

            if layout is not None:
                render = layout

            navigation = []

            if page > 0:
                navigation.append(bind(button=(self.t(key="tgm.prev"), partial(render, page=page - 1))))

            if page + 1 < pages:
                navigation.append(bind(button=(self.t(key="tgm.next"), partial(render, page=page + 1))))

            rows.append(navigation)
            caption += f"\n\n{self.t(key='tgm.page', i=page + 1, n=pages)}"

        rows.append([bind(button=(self.t(key="tgm.back"), back))])
        self._actions = callbacks
        self.state.settings_actions = callbacks
        await show_inline_menu(bridge=self.bridge, cb=self._callback.get(), text=caption, reply_markup=build_inline_keyboard(rows=rows))

    async def confirm(self, *, title: str, action: Action, back: Action) -> None:
        """Ask for an explicit inline confirmation before mutating saved data"""
        await self.show(title=title, buttons=[(f"✓ {self.t(key='common.yes')}", action)], back=back)

    async def ask(self, *, prompt: str, optional: bool = False, secret: bool = False) -> str | None:
        """Read a field only while the originating settings screen is active"""
        if self.state.settings_actions is not self._actions:
            return None

        value = await ask_value(hint_html=escape_html(value=prompt), bridge=self.bridge, state=self.state, localization=self.localization, inline=True, optional=optional, delete_reply=secret)

        if value is not None:
            self._callback.set(None)

        return value
