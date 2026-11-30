from necli.interfaces.cli.commands.definitions.contracts import (
    CommandContext,
    CommandDefinition,
    SlashResult,
)


async def _unbound(context: CommandContext) -> SlashResult:
    """Invoke the frontend action bound to this command definition"""
    return await context.actions[context.command_name](context=context)


COMMAND_DEFINITIONS = (
    CommandDefinition(name="/new", category="session", desc_key="help.new", handler=_unbound, action=True),
    CommandDefinition(name="/branch", category="session", desc_key="help.branch", handler=_unbound, action=True),
    CommandDefinition(name="/git", category="session", desc_key="help.git", handler=_unbound, immediate=True),
    CommandDefinition(name="/mentor", category="session", desc_key="help.mentor", handler=_unbound, immediate=True),
    CommandDefinition(name="/sessions", category="session", desc_key="help.sessions", handler=_unbound),
    CommandDefinition(name="/export", category="session", desc_key="help.export", handler=_unbound, immediate=True),
    CommandDefinition(name="/compress", category="session", desc_key="help.compress", handler=_unbound, action=True),
    CommandDefinition(name="/reflect", category="session", desc_key="help.reflect", handler=_unbound, action=True),
    CommandDefinition(name="/api", category="model", desc_key="help.api", handler=_unbound, immediate=True),
    CommandDefinition(name="/models", category="model", desc_key="help.models", handler=_unbound, immediate=True),
    CommandDefinition(name="/autoprune", category="model", desc_key="help.autoprune", handler=_unbound, immediate=True),
    CommandDefinition(name="/proxy", category="model", desc_key="help.proxy", handler=_unbound, args_hint="[URL|off]", action=True, immediate=True),
    CommandDefinition(name="/permissions", category="tools", desc_key="help.permissions", handler=_unbound, immediate=True),
    CommandDefinition(name="/sandbox", category="tools", desc_key="help.sandbox", handler=_unbound, immediate=True),
    CommandDefinition(name="/tools", category="tools", desc_key="help.tools", handler=_unbound, immediate=True),
    CommandDefinition(name="/skills", category="tools", desc_key="help.skills", handler=_unbound, immediate=True),
    CommandDefinition(name="/plugin", category="tools", desc_key="help.plugin", handler=_unbound, args_hint="[install|list|enable|disable|update|remove|marketplace|run]", immediate=True),
    CommandDefinition(name="/agents", category="tools", desc_key="help.agents", handler=_unbound, immediate=True),
    CommandDefinition(name="/tasks", category="tools", desc_key="help.tasks", handler=_unbound, immediate=True),
    CommandDefinition(name="/ui", category="display", desc_key="help.ui", handler=_unbound, immediate=True),
    CommandDefinition(name="/keybinds", category="display", desc_key="help.keybinds", handler=_unbound, immediate=True),
    CommandDefinition(name="/statusline", category="display", desc_key="help.statusline", handler=_unbound, immediate=True),
    CommandDefinition(name="/lang", category="display", desc_key="help.lang", handler=_unbound, immediate=True),
    CommandDefinition(name="/plan", category="display", desc_key="help.plan", handler=_unbound, immediate=True),
    CommandDefinition(name="/help", category="misc", desc_key="help.help", handler=_unbound, immediate=True),
    CommandDefinition(name="/poke", category="misc", desc_key="help.poke", handler=_unbound, args_hint="[question]", action=True, immediate=True),
    CommandDefinition(name="/mcp", category="tools", desc_key="help.mcp", handler=_unbound, immediate=True),
    CommandDefinition(name="/lsp", category="tools", desc_key="help.lsp", handler=_unbound, immediate=True),
    CommandDefinition(name="/helpers", category="model", desc_key="help.helpers", handler=_unbound, immediate=True),
    CommandDefinition(name="/prompts", category="model", desc_key="help.prompts", handler=_unbound, immediate=True),
    CommandDefinition(name="/params", category="model", desc_key="help.params", handler=_unbound, immediate=True),
    CommandDefinition(name="/stats", category="misc", desc_key="help.stats", handler=_unbound, args_hint="[N]", immediate=True),
    CommandDefinition(name="/insights", category="misc", desc_key="help.insights", handler=_unbound),
    CommandDefinition(name="/copy", category="misc", desc_key="help.copy", handler=_unbound, args_hint="[N]", action=True),
    CommandDefinition(name="/tg", category="misc", desc_key="help.tg", handler=_unbound, immediate=True),
)
