from __future__ import annotations

from click.testing import CliRunner


def test_commands_are_statically_registered_and_keep_original_help(monkeypatch):
    """Click can list both commands without a string-based module loader."""
    import necli.cli as main
    from necli.interfaces.cli.commands.interactive import interactive
    from necli.interfaces.headless.command import run_command

    monkeypatch.setattr(main, "initialize_process", lambda: None)
    assert type(main.cli).__name__ == "Group"
    assert main.cli.commands == {"cli": interactive, "run": run_command}
    help_result = CliRunner().invoke(main.cli, ["--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "Interactive terminal chat" in help_result.output
    assert "Headless one-shot and continuous integration mode" in help_result.output


def test_subcommand_help_never_constructs_terminal_runtime(monkeypatch):
    """Neither help branch should construct an agent or a provider registry."""
    import necli.cli as main
    from necli.bootstrap import terminal_root

    def unexpected():
        raise AssertionError("constructed runtime during --help")

    monkeypatch.setattr(main, "initialize_process", lambda: None)
    monkeypatch.setattr(terminal_root, "build_terminal_invocation", unexpected)
    for command in ("cli", "run"):
        result = CliRunner().invoke(main.cli, [command, "--help"])
        assert result.exit_code == 0, result.output


