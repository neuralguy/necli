from __future__ import annotations

"""Dispatch slash invocations through registered command definitions

Functions:
    _handle_slash - Invokes a registered command handler
"""

from typing import TYPE_CHECKING

from rich.text import Text

from necli.application.diagnostics import emit
from necli.application.frontend.dependencies import FrontendServices
from necli.application.skills.service import format_skill_instructions
from necli.interfaces.cli.commands.definitions.catalog import COMMAND_DEFINITIONS
from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.commands.definitions.registry import COMMAND_ACTIONS
from necli.interfaces.cli.ui.configuration.i18n import t as tr

if TYPE_CHECKING:
    from necli.interfaces.cli.ui.shell import Shell


async def _handle_slash(cmd: str, model: str, session, *, skills, services: FrontendServices, shell: Shell, insights_tasks=None, insights_generate=None, settings_action=None, telegram_bridge=None, projection=None) -> SlashResult:
    """Invoke the definition registered for the slash command"""
    emit(
        sink=services.diagnostics, level="info",
        event_name="cli.slash.invoked", message="slash command invoked",
        values={"command": cmd[:80], "model": model},
    )
    parts = cmd.split(maxsplit=1)

    if not parts:
        return SlashResult()

    head = parts[0]
    rest = ""

    if len(parts) > 1:
        rest = parts[1]

    definition = next((definition for definition in COMMAND_DEFINITIONS if definition.name == head), None)

    if definition is None:
        skill = skills.load(name=head.removeprefix("/"))

        if skill is not None:
            return SlashResult(skill_prompt=format_skill_instructions(skill=skill, arguments=rest))

        if shell is not None:
            shell.show_notice(renderable=Text(text=tr(key="slash.unknown_command", command=head), style=shell.ui.settings.get(key="styles.secondary")))
        return SlashResult()

    context = CommandContext(command_name=definition.name, model=model, session=session, skills=skills, rest=rest, tool_service=services.tools, integration_service=services.integrations, services=services, shell=shell, actions=COMMAND_ACTIONS, insights_tasks=insights_tasks, insights_generate=insights_generate, settings_action=settings_action, telegram_bridge=telegram_bridge, projection=projection)
    return await definition.handler(context=context)
