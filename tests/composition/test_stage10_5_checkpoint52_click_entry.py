from __future__ import annotations

from click.testing import CliRunner


def test_cli_registers_public_commands():
    """Register terminal, one-shot, server, and standalone Telegram entry points"""
    import necli.cli as main
    from necli.interfaces.cli.commands.interactive import interactive
    from necli.interfaces.headless.command import run_command
    from necli.interfaces.headless.server import serve_command

    from necli.interfaces.telegram.command import telegram_command

    assert main.cli.commands == {"cli": interactive, "run": run_command, "serve": serve_command, "tg": telegram_command}


def test_subcommand_help_never_constructs_terminal_runtime(monkeypatch):
    """Display subcommand help without constructing the terminal runtime"""
    import necli.cli as main
    from necli.bootstrap import terminal_entry

    def unexpected():
        raise AssertionError("constructed runtime during --help")

    monkeypatch.setattr(main, "initialize_process", lambda **kwargs: None)
    monkeypatch.setattr(terminal_entry, "_exec_composed_runtime", unexpected)
    for command in ("cli", "run", "serve", "tg"):
        result = CliRunner().invoke(main.cli, [command, "--help"])
        assert result.exit_code == 0, result.output


