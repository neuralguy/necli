"""Define slash-command metadata as the shared source for dispatch, scheduling, completion, and help

Constants:
    COMMANDS: Stores canonical slash-command metadata consumed across the interactive command layer

Classes:
    SlashCommand: Describes one slash command, its rendering metadata, and scheduling behavior

Functions:
    lookup: Resolves a canonical command from the shared registry
    is_immediate: Returns whether a registered command may execute while another turn is active
    command_label: Renders one canonical command label from shared metadata
    by_category: Groups registered commands in configured category order
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SlashCommand:
    """Describe one slash command and the metadata consumed by command views"""

    name: str
    category: str
    desc_key: str
    args_hint: str = ""
    completable: bool = True
    action: bool = False
    immediate: bool = False


COMMANDS: tuple[SlashCommand, ...] = (
    SlashCommand(name="/new", category="session", desc_key="help.new", action=True),
    SlashCommand(
        name="/branch",
        category="session",
        desc_key="help.branch",
        action=True,
    ),
    SlashCommand(
        name="/commit",
        category="session",
        desc_key="help.commit",
        args_hint="[hint]",
        action=True,
    ),
    SlashCommand(
        name="/git",
        category="session",
        desc_key="help.git",
        immediate=True,
    ),
    SlashCommand(name="/sessions", category="session", desc_key="help.sessions"),
    SlashCommand(
        name="/compress",
        category="session",
        desc_key="help.compress",
        action=True,
    ),
    SlashCommand(
        name="/reflect",
        category="session",
        desc_key="help.reflect",
        action=True,
    ),
    SlashCommand(
        name="/goal",
        category="session",
        desc_key="help.goal",
    ),
    SlashCommand(name="/api", category="model", desc_key="help.api", immediate=True),
    SlashCommand(
        name="/models",
        category="model",
        desc_key="help.models",
        immediate=True,
    ),
    SlashCommand(
        name="/autoprune",
        category="model",
        desc_key="help.autoprune",
        immediate=True,
    ),
    SlashCommand(
        name="/proxy",
        category="model",
        desc_key="help.proxy",
        args_hint="[URL|off]",
        action=True,
        immediate=True,
    ),
    SlashCommand(
        name="/permissions",
        category="tools",
        desc_key="help.permissions",
        immediate=True,
    ),
    SlashCommand(name="/tools", category="tools", desc_key="help.tools"),
    SlashCommand(
        name="/skills",
        category="tools",
        desc_key="help.skills",
        immediate=True,
    ),
    SlashCommand(
        name="/agents",
        category="tools",
        desc_key="help.agents",
        immediate=True,
    ),
    SlashCommand(
        name="/themes",
        category="display",
        desc_key="help.themes",
        immediate=True,
    ),
    SlashCommand(
        name="/plan",
        category="display",
        desc_key="help.plan",
        immediate=True,
    ),
    SlashCommand(name="/help", category="misc", desc_key="help.help", immediate=True),
    SlashCommand(
        name="/poke",
        category="misc",
        desc_key="help.poke",
        args_hint="[question]",
        action=True,
        immediate=True,
    ),
    SlashCommand(
        name="/settings",
        category="misc",
        desc_key="help.settings",
        immediate=True,
    ),
    SlashCommand(
        name="/stats",
        category="misc",
        desc_key="help.stats",
        args_hint="[N]",
        immediate=True,
    ),
    SlashCommand(
        name="/insights",
        category="misc",
        desc_key="help.insights",
    ),
    SlashCommand(
        name="/copy",
        category="misc",
        desc_key="help.copy",
        args_hint="[N]",
        action=True,
    ),
    SlashCommand(name="/tg", category="misc", desc_key="help.tg", immediate=True),
)


def lookup(name: str) -> SlashCommand | None:
    """Resolve a canonical command from the shared registry"""

    for command in COMMANDS:
        if name == command.name:
            return command

    return None


def is_immediate(name: str) -> bool:
    """Return whether a registered command may execute while another turn is active"""
    command = lookup(name=name)

    if command is None:
        return False

    return command.immediate


def command_label(name: str, *, include_action: bool = False) -> str:
    """Render one canonical command label from shared metadata"""
    command = lookup(name=name)

    if command is None:
        return name

    label = command.name

    if command.args_hint:
        label = f"{label} {command.args_hint}"

    if include_action and command.action:
        label += " · act"

    return label


def by_category() -> list[tuple[str, str, list[SlashCommand]]]:
    """Group registered commands in configured category order"""
    return [
        (
            category,
            label_key,
            [command for command in COMMANDS if command.category == category],
        )
        for category, label_key in (
            ("session", "help.cat_session"),
            ("model", "help.cat_model"),
            ("tools", "help.cat_tools"),
            ("display", "help.cat_display"),
            ("misc", "help.cat_misc"),
        )
    ]
