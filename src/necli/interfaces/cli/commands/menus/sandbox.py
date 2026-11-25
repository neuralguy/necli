from pathlib import Path

from necli.application.sandbox import SandboxMode, SandboxSettings, parse_sandbox_directories
from necli.interfaces.cli.commands.definitions.contracts import CommandContext, SlashResult
from necli.interfaces.cli.commands.menus._style import card_menu
from necli.interfaces.cli.ui.overlays import ask_text


async def sandbox_interactive(*, context: CommandContext) -> SlashResult:
    """Choose a filesystem scope and optionally edit its directory list"""
    shell = context.shell
    ui = shell.ui
    translate = ui.localization.t
    settings = context.services.settings
    workspace = Path(context.session.working_dir or ".")
    saved = SandboxSettings.load(settings=settings)
    modes = tuple(SandboxMode)
    choice = await card_menu(
        items=[{"label": translate(key=f"sandbox.mode.{mode.value}")} for mode in modes],
        current=modes.index(saved.mode), title=translate(key="sandbox.title"),
        facts=(translate(key="sandbox.scope", path=str(workspace.resolve())), translate(key="sandbox.shell")),
        wrap_facts=True, framed=True, shell=shell, ui=ui,
    )

    if choice is None:
        return SlashResult()

    mode = modes[choice]
    directories = saved.directories

    if mode is SandboxMode.CUSTOM:
        def validate(value: str) -> str | None:
            """Keep the editor open unless the entire directory list is valid"""
            nonlocal directories

            try:
                directories = parse_sandbox_directories(text=value, workspace=workspace)
            except (OSError, ValueError, RuntimeError):
                return translate(key="sandbox.invalid_directories")

            return None

        value = await ask_text(
            label=translate(key="sandbox.directories"), default="; ".join(str(path) for path in directories),
            validate=validate, shell=shell, ui=ui,
        )

        if value is None:
            return SlashResult()

    SandboxSettings(mode=mode, directories=directories).save(settings=settings)
    return SlashResult()
