from __future__ import annotations

from typing import TYPE_CHECKING

from necli.application.frontend.dependencies import FrontendServices
from necli.core.ports.frontend_settings import (
    PermissionDecisionValue,
    PermissionScope,
    PermissionSettings,
)
from necli.interfaces.cli.commands.menus._style import card_menu, confirm_delete, facts_line
from necli.interfaces.cli.ui.dependencies import UiDependencies

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell

_DECISION_STYLE = {"ask": "dim", "allow": "success", "deny": "error"}


def _scope_hint(scope: PermissionScope, *, ui: UiDependencies) -> str:
    """Return the localized label for one permission scope"""
    if scope == "session":
        return ui.localization.t(key="perms.scope.session")

    if scope == "process":
        return ui.localization.t(key="perms.scope.process")

    return ui.localization.t(key="perms.scope.forever")


def _tool_item(tool: str, *, permissions: PermissionSettings, ui: UiDependencies) -> dict:
    """Build one permission menu row from a tool decision and scope"""
    decision = permissions.get_decision(tool=tool)
    scope = permissions.get_scope(tool=tool)

    if decision == "allow":
        icon = "✓"
    elif decision == "deny":
        icon = "✗"
    else:
        icon = "·"

    if scope is None:
        hint = ""
    else:
        hint = _scope_hint(scope=scope, ui=ui)

    style = _DECISION_STYLE[decision]
    return {
        "icon": icon,
        "icon_style": style,
        "label": tool,
        "hint": hint,
        "badge": decision,
        "badge_style": style,
    }


async def _tool_detail_menu(
    tool: str, *, permissions: PermissionSettings, shell: Shell, ui: UiDependencies
) -> None:
    """Open decision actions for one tool"""
    decision = permissions.get_decision(tool=tool)
    scope = permissions.get_scope(tool=tool)

    if scope is None:
        scope_label = ""
    else:
        scope_label = _scope_hint(scope=scope, ui=ui)

    choice = await card_menu(
        items=[
            {
                "label": ui.localization.t(key="perms.allow_session_long"),
                "hint": ui.localization.t(key="perms.allow_session_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": ui.localization.t(key="perms.allow_process_long"),
                "hint": ui.localization.t(key="perms.allow_process_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": ui.localization.t(key="perms.allow_forever_long"),
                "hint": ui.localization.t(key="perms.allow_forever_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": ui.localization.t(key="perms.deny_session_long"),
                "icon": "✗",
                "icon_style": "error",
            },
            {
                "label": ui.localization.t(key="perms.deny_forever_long"),
                "icon": "✗",
                "icon_style": "error",
            },
            {
                "label": ui.localization.t(key="perms.reset_one"),
                "hint": ui.localization.t(key="perms.reset_one_hint"),
                "icon": "·",
                "icon_style": "dim",
            },
        ],
        title=tool,
        status=decision,
        status_style=_DECISION_STYLE[decision],
        facts=[facts_line(ui.localization.t(key="perms.detail_title", name=tool), scope_label)],
        shell=shell,
        ui=ui,
    )

    if choice is None:
        return

    if choice == 0:
        permissions.set_decision(tool=tool, decision="allow", scope="session")
    elif choice == 1:
        permissions.set_decision(tool=tool, decision="allow", scope="process")
    elif choice == 2:
        permissions.set_decision(tool=tool, decision="allow", scope="forever")
    elif choice == 3:
        permissions.set_decision(tool=tool, decision="deny", scope="session")
    elif choice == 4:
        permissions.set_decision(tool=tool, decision="deny", scope="forever")
    elif choice == 5:
        permissions.reset_tool(tool=tool)


async def permissions_interactive(
    *, permissions: PermissionSettings, services: FrontendServices, shell: Shell, ui: UiDependencies
) -> None:
    """Open all tool permissions and bulk actions"""
    while True:
        tools = [str(tool["name"]) for tool in services.tools.list_tools()]
        items = [_tool_item(tool=tool, permissions=permissions, ui=ui) for tool in tools]
        items.append({"label": ui.localization.t(key="perms.allow_all_title"), "skip": True})
        items.append(
            {
                "label": ui.localization.t(key="perms.allow_all"),
                "hint": ui.localization.t(key="perms.allow_all_hint"),
                "action": True,
            }
        )
        items.append(
            {
                "label": ui.localization.t(key="perms.reset_all"),
                "hint": ui.localization.t(key="perms.reset_all_hint"),
                "action": True,
            }
        )
        allow_index = len(items) - 2
        reset_index = len(items) - 1
        counts: dict[PermissionDecisionValue, int] = {"allow": 0, "deny": 0, "ask": 0}

        for tool in tools:
            decision = permissions.get_decision(tool=tool)
            counts[decision] += 1

        choice = await card_menu(
            items=items,
            title=ui.localization.t(key="perms.title"),
            facts=[
                facts_line(
                    f"{counts['allow']} allow",
                    f"{counts['deny']} deny",
                    f"{counts['ask']} ask",
                    f"{len(tools)} tools",
                )
            ],
            shell=shell,
            ui=ui,
        )

        if choice is None:
            return

        if choice == allow_index:
            scope_choice = await card_menu(
                items=[
                    {
                        "label": ui.localization.t(key="perms.scope_session"),
                        "hint": ui.localization.t(key="perms.scope_session_hint"),
                    },
                    {
                        "label": ui.localization.t(key="perms.scope_process"),
                        "hint": ui.localization.t(key="perms.scope_process_hint"),
                    },
                    {
                        "label": ui.localization.t(key="perms.scope_forever"),
                        "hint": ui.localization.t(key="perms.scope_forever_hint"),
                    },
                ],
                title=ui.localization.t(key="perms.allow_all_title"),
                shell=shell,
                ui=ui,
            )

            if scope_choice == 0:
                scope: PermissionScope = "session"
            elif scope_choice == 1:
                scope = "process"
            elif scope_choice == 2:
                scope = "forever"
            else:
                continue

            # A bulk choice is an explicit override, not a collection of
            # weaker scoped entries shadowed by an earlier session decision.
            permissions.set_decision(tool="*", decision="allow", scope=scope)
            for tool in tools:
                permissions.set_decision(tool=tool, decision="allow", scope=scope)

            continue

        if choice == reset_index:
            if await confirm_delete(
                question=ui.localization.t(key="perms.reset_q"), shell=shell, ui=ui
            ):
                permissions.reset_all()

            continue

        if choice < len(tools):
            await _tool_detail_menu(tool=tools[choice], permissions=permissions, shell=shell, ui=ui)
