from click.testing import CliRunner


def test_cli_initializes_process(monkeypatch):
    """Check invoking the root callback initializes process setup explicitly"""
    import necli.cli as main

    calls = []
    monkeypatch.setattr(main, "initialize_process", lambda **kwargs: calls.append("initialize"))
    runner = CliRunner()
    result = runner.invoke(main.cli, ["cli", "--help"])
    assert result.exit_code == 0
    assert calls == ["initialize"]


def test_exit_terminal_cleanup_receives_diagnostics(monkeypatch):
    """The process exit handler must be callable without a missing DI argument."""
    from necli.application.diagnostics import NullDiagnosticSink
    from necli.bootstrap import process
    from necli.interfaces.cli.ui.terminal_title import reset_terminal_title

    registrations = []
    monkeypatch.setattr(
        process.atexit,
        "register",
        lambda callback, **kwargs: registrations.append((callback, kwargs)),
    )
    monkeypatch.setattr(process.logging_service, "setup_logging", lambda: None)
    monkeypatch.setattr(process.sys, "platform", "win32")
    process.initialize_process()
    assert len(registrations) == 1
    callback, kwargs = registrations[0]
    assert callback is reset_terminal_title
    assert isinstance(kwargs["diagnostics"], NullDiagnosticSink)
    callback(**kwargs)
