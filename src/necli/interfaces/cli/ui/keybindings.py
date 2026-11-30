from __future__ import annotations

from collections.abc import Callable

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import KEY_ALIASES, Keys

DEFAULT_KEYBINDS = {
    "submit": "enter",
    "newline": "alt+enter",
    "previous": "up",
    "next": "down",
    "interrupt": "ctrl+c",
    "exit": "ctrl+d",
    "mode": "tab",
    "complete": "ctrl+space",
    "replay": "ctrl+o",
    "cut": "ctrl+x",
    "paste": "ctrl+v",
    "paste_image": "ctrl+p",
    "dictation": "ctrl+t",
    "delete_word_before": "alt+backspace",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "word_left": "ctrl+left",
    "word_right": "ctrl+right",
    "line_start": "ctrl+a",
    "line_end": "ctrl+e",
    "delete_line_before": "ctrl+w",
    "clear_line_before": "ctrl+u",
    "delete_line_after": "ctrl+k",
    "page_up": "pageup",
    "page_down": "pagedown",
    "backspace": "backspace",
    "delete": "delete",
    "delete_word_after": "ctrl+delete",
}


class KeybindError(ValueError):
    """Describe invalid keyboard configuration for localized presentation"""

    def __init__(self, *, reason: str, action: str = "") -> None:
        """Keep the validation category and conflicting action"""
        self.reason = reason
        self.action = action
        super().__init__(f"{reason}: {action}")


def parse_keybind(*, value: str) -> tuple[Keys | str, ...]:
    """Parse one terminal shortcut while reserving plain typing and protocol keys"""
    normalized = value.strip().lower()

    if normalized in ("", "off"):
        return ()

    normalized = normalized.replace("ctrl+", "c-").replace("ctrl-", "c-")
    normalized = normalized.replace("alt+", "a-").replace("alt-", "a-")
    normalized = normalized.replace("shift+", "s-").replace("shift-", "s-")
    normalized = normalized.replace("+", "-")
    prefix: tuple[Keys | str, ...] = ()

    if normalized.startswith("a-"):
        prefix = (Keys.Escape,)
        normalized = normalized[2:]

    normalized = KEY_ALIASES.get(normalized, normalized)

    try:
        key = Keys(value=normalized)
    except ValueError as error:
        if prefix and len(normalized) == 1 and normalized.isprintable() and not normalized.isspace():
            return (*prefix, normalized)

        raise KeybindError(reason="invalid") from error

    if key == Keys.Escape or key.value.startswith("<"):
        raise KeybindError(reason="invalid")

    return (*prefix, key)


def resolve_keybinds(*, overrides: object) -> dict[str, tuple[Keys | str, ...]]:
    """Resolve defaults and reject malformed, unknown or conflicting shortcuts"""
    if not isinstance(overrides, dict):
        raise KeybindError(reason="invalid")

    for action, value in overrides.items():
        if action not in DEFAULT_KEYBINDS:
            raise KeybindError(reason="unknown", action=str(action))

        if not isinstance(value, str):
            raise KeybindError(reason="invalid", action=action)

    resolved = {}
    used = {}

    for action, default in DEFAULT_KEYBINDS.items():
        keys = parse_keybind(value=overrides.get(action, default))

        if not keys and action == "submit":
            raise KeybindError(reason="submit_required")

        if keys:
            if keys in used:
                other = used[keys]

                if other in overrides and action not in overrides:
                    other = action

                raise KeybindError(reason="conflict", action=other)

            used[keys] = action

        resolved[action] = keys

    return resolved


class KeyboardBindings(KeyBindings):
    """Apply configurable input actions while keeping overlay shortcuts unchanged"""

    def __init__(self, *, overlay_active: Callable[[], bool]) -> None:
        """Own handlers and resolved shortcuts for one terminal instance"""
        super().__init__()
        self._overlay_active = overlay_active
        self._handlers: dict[str, tuple[Callable, bool]] = {}
        self._keys = resolve_keybinds(overrides={})

    def action(self, *, name: str, eager: bool = True, keep_overlay: bool = True) -> Callable:
        """Register a main-input action with an optional fixed overlay shortcut"""
        def register(handler: Callable) -> Callable:
            """Bind the handler and retain it for future input remapping"""
            def overlay_handler(event) -> None:
                """Route overlay keys and consume retired main-input shortcuts"""
                if self._overlay_active():
                    handler(event=event)

            keys = parse_keybind(value=DEFAULT_KEYBINDS[name])

            def overlay_enabled() -> bool:
                """Preserve overlay keys without shadowing reassigned input actions"""
                return self._overlay_active() or keys not in self._keys.values()

            if keep_overlay:
                self.add(*keys, filter=Condition(func=overlay_enabled), eager=eager)(overlay_handler)

            self._handlers[name] = (handler, eager)

            if self._keys[name]:
                self.add(
                    *self._keys[name], filter=~Condition(func=self._overlay_active), eager=eager,
                )(handler)

            return handler

        return register

    def configure(self, *, overrides: object) -> None:
        """Replace input shortcuts atomically without replacing the active key registry"""
        resolved = resolve_keybinds(overrides=overrides)

        for name, (handler, _) in self._handlers.items():
            if self._keys[name]:
                self.remove(handler)

        self._keys = resolved

        for name, (handler, eager) in self._handlers.items():
            if self._keys[name]:
                self.add(
                    *self._keys[name], filter=~Condition(func=self._overlay_active), eager=eager,
                )(handler)
