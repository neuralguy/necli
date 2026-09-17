"""Manage tool permission decisions and scopes through interactive command menus

Constants:
    _DECISION_STYLE: Maps permission decisions to semantic color roles

Functions:
    _scope_hint: Returns the localized label for one permission scope
    _tool_item: Builds one permission menu row from a tool decision and scope
    _tool_detail_menu: Opens decision actions for one tool
    permissions_interactive: Opens all tool permissions and bulk actions
"""

from commands.menus._style import card_menu, confirm_delete, facts_line
from config.i18n import t as tr
from config.permissions import (
    Decision,
    Scope,
    get_decision,
    get_scope,
    reset_all,
    reset_tool,
    set_decision,
)
from tools.runtime.registry import list_tools

_DECISION_STYLE = {"ask": "dim", "allow": "success", "deny": "error"}


def _scope_hint(scope: Scope) -> str:
    """Return the localized label for one permission scope"""

    if scope == "session":
        return tr(key="perms.scope.session")

    if scope == "process":
        return tr(key="perms.scope.process")

    return tr(key="perms.scope.forever")


def _tool_item(tool: str) -> dict:
    """Build one permission menu row from a tool decision and scope"""
    decision = get_decision(tool=tool)
    scope = get_scope(tool=tool)

    if decision == "allow":
        icon = "✓"
    elif decision == "deny":
        icon = "✗"
    else:
        icon = "·"

    if scope is None:
        hint = ""
    else:
        hint = _scope_hint(scope=scope)

    style = _DECISION_STYLE[decision]
    return {
        "icon": icon,
        "icon_style": style,
        "label": tool,
        "hint": hint,
        "badge": decision,
        "badge_style": style,
    }


async def _tool_detail_menu(tool: str) -> None:
    """Open decision actions for one tool"""
    decision = get_decision(tool=tool)
    scope = get_scope(tool=tool)

    if scope is None:
        scope_label = ""
    else:
        scope_label = _scope_hint(scope=scope)

    choice = await card_menu(
        items=[
            {
                "label": tr(key="perms.allow_session_long"),
                "hint": tr(key="perms.allow_session_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": tr(key="perms.allow_process_long"),
                "hint": tr(key="perms.allow_process_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": tr(key="perms.allow_forever_long"),
                "hint": tr(key="perms.allow_forever_hint_short"),
                "icon": "✓",
                "icon_style": "success",
            },
            {
                "label": tr(key="perms.deny_session_long"),
                "icon": "✗",
                "icon_style": "error",
            },
            {
                "label": tr(key="perms.deny_forever_long"),
                "icon": "✗",
                "icon_style": "error",
            },
            {
                "label": tr(key="perms.reset_one"),
                "hint": tr(key="perms.reset_one_hint"),
                "icon": "·",
                "icon_style": "dim",
            },
        ],
        title=tool,
        status=decision,
        status_style=_DECISION_STYLE[decision],
        facts=[
            facts_line(
                tr(key="perms.detail_title", name=tool),
                scope_label,
            )
        ],
    )

    if choice is None:
        return

    if choice == 0:
        set_decision(tool=tool, decision="allow", scope="session")
    elif choice == 1:
        set_decision(tool=tool, decision="allow", scope="process")
    elif choice == 2:
        set_decision(tool=tool, decision="allow", scope="forever")
    elif choice == 3:
        set_decision(tool=tool, decision="deny", scope="session")
    elif choice == 4:
        set_decision(tool=tool, decision="deny", scope="forever")
    elif choice == 5:
        reset_tool(tool=tool)


async def permissions_interactive() -> None:
    """Open all tool permissions and bulk actions"""

    while True:
        tools = [tool for tool in list_tools() if tool != "poll"]
        items = [_tool_item(tool=tool) for tool in tools]
        items.append({"label": tr(key="perms.allow_all_title"), "skip": True})
        items.append(
            {
                "label": tr(key="perms.allow_all"),
                "hint": tr(key="perms.allow_all_hint"),
                "action": True,
            }
        )
        items.append(
            {
                "label": tr(key="perms.reset_all"),
                "hint": tr(key="perms.reset_all_hint"),
                "action": True,
            }
        )
        allow_index = len(items) - 2
        reset_index = len(items) - 1
        counts: dict[Decision, int] = {"allow": 0, "deny": 0, "ask": 0}

        for tool in tools:
            decision = get_decision(tool=tool)
            counts[decision] += 1

        choice = await card_menu(
            items=items,
            title=tr(key="perms.title"),
            facts=[
                facts_line(
                    f"{counts['allow']} allow",
                    f"{counts['deny']} deny",
                    f"{counts['ask']} ask",
                    f"{len(tools)} tools",
                )
            ],
        )

        if choice is None:
            return

        if choice == allow_index:
            scope_choice = await card_menu(
                items=[
                    {
                        "label": tr(key="perms.scope_session"),
                        "hint": tr(key="perms.scope_session_hint"),
                    },
                    {
                        "label": tr(key="perms.scope_process"),
                        "hint": tr(key="perms.scope_process_hint"),
                    },
                    {
                        "label": tr(key="perms.scope_forever"),
                        "hint": tr(key="perms.scope_forever_hint"),
                    },
                ],
                title=tr(key="perms.allow_all_title"),
            )

            if scope_choice == 0:
                scope: Scope = "session"
            elif scope_choice == 1:
                scope = "process"
            elif scope_choice == 2:
                scope = "forever"
            else:
                continue

            for tool in tools:
                set_decision(tool=tool, decision="allow", scope=scope)

            continue

        if choice == reset_index:
            if await confirm_delete(question=tr(key="perms.reset_q")):
                reset_all()

            continue

        if choice < len(tools):
            await _tool_detail_menu(tool=tools[choice])