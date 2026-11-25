from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.keybindings import DEFAULT_KEYBINDS, KeybindError, resolve_keybinds

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def keybinds_interactive(
    *, services: FrontendServices, ui: UiDependencies, shell: Shell,
) -> None:
    """Edit persisted input shortcuts without changing keyboard behavior in menus"""
    localization = ui.localization
    actions = list(DEFAULT_KEYBINDS)
    cursor = 0

    while True:
        overrides = services.settings.get(key="keybinds", default={})
        items = []

        for name, default in DEFAULT_KEYBINDS.items():
            badge = overrides.get(name, default)

            if not badge or badge == "off":
                badge = localization.t(key="keybinds.disabled")

            items.append({"label": localization.t(key=f"keybinds.{name}"), "badge": badge})

        items.extend([
            {"separator": True, "label": ""},
            {"label": localization.t(key="keybinds.reset"), "action": True},
        ])
        choice = await card_menu(
            items=items, current=cursor, title=localization.t(key="keybinds.title"),
            facts=(localization.t(key="keybinds.scope"),), framed=True, shell=shell, ui=ui,
        )

        if choice is None:
            return

        cursor = choice

        if choice == len(actions) + 1:
            if await overlays.confirm(
                question=localization.t(key="keybinds.reset_confirm"), shell=shell, ui=ui,
            ):
                services.settings.set_value(key="keybinds", value={})
                shell.kb.configure(overrides={})
                shell.invalidate()

            continue

        action = actions[choice]

        def validate(raw: str, *, overrides=overrides, action=action) -> str | None:
            """Validate the complete proposed map and localize any conflict"""
            candidate = dict(overrides)

            value = raw.strip().lower()

            if value:
                candidate[action] = value
            else:
                candidate.pop(action, None)

            try:
                resolve_keybinds(overrides=candidate)
            except KeybindError as error:
                other = error.action

                if other in DEFAULT_KEYBINDS:
                    other = localization.t(key=f"keybinds.{other}")

                return localization.t(key=f"keybinds.error_{error.reason}", action=other)

            return None

        raw = await overlays.ask_text(
            label=localization.t(
                key="keybinds.edit", action=localization.t(key=f"keybinds.{action}"),
                current=overrides.get(action, DEFAULT_KEYBINDS[action]),
            ),
            validate=validate,
            shell=shell, ui=ui,
        )

        if raw is None:
            continue

        value = raw.strip().lower()

        if value and value != DEFAULT_KEYBINDS[action]:
            overrides[action] = value
        else:
            overrides.pop(action, None)

        services.settings.set_value(key="keybinds", value=overrides)
        shell.kb.configure(overrides=overrides)
        shell.invalidate()
