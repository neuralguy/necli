from necli.interfaces.cli.commands.definitions.catalog import COMMAND_DEFINITIONS
from necli.interfaces.cli.commands.definitions.contracts import CommandDefinition as SlashCommand


COMMANDS = COMMAND_DEFINITIONS
PRIORITY_COMMANDS: tuple[str, ...] = ("/models", "/api", "/new")


def lookup(name: str) -> SlashCommand | None:
    """Resolve a canonical command's display metadata"""
    return next((command for command in COMMANDS if name == command.name), None)


def is_immediate(name: str) -> bool:
    """Report whether a registered command may run during another turn"""
    command = lookup(name=name)

    if command is None:
        return False

    return command.immediate


def command_label(name: str, *, include_action: bool = False) -> str:
    """Render one canonical command label"""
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
