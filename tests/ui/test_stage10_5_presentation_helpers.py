from types import SimpleNamespace

from necli.interfaces.cli.ui import clipboard_copy, terminal_title


def test_terminal_title_sanitizes_control_characters(monkeypatch):
    """Check title control output remains sanitized"""
    output = SimpleNamespace(
        isatty=lambda: True, write=lambda value: writes.append(value), flush=lambda: None
    )
    writes = []
    monkeypatch.setattr(terminal_title.sys, "__stdout__", output)
    monkeypatch.setenv("TERM", "xterm")

    terminal_title.set_terminal_title(
        "A\x1bB\nC", diagnostics=SimpleNamespace(record=lambda **kwargs: None)
    )

    assert writes == ["\x1b]2;AB C\x07"]


def test_clipboard_copy_preserves_unicode(monkeypatch):
    """Check clipboard subprocess receives UTF-8 text"""
    captured = {}
    monkeypatch.setattr(
        clipboard_copy.shutil, "which", lambda name: "/bin/tool" if name == "wl-copy" else None
    )
    monkeypatch.setattr(
        clipboard_copy.subprocess,
        "run",
        lambda command, **kwargs: (
            captured.update(command=command, **kwargs) or SimpleNamespace(returncode=0)
        ),
    )

    assert clipboard_copy.copy_to_clipboard(text="café") is None
    assert captured["input"] == "café".encode()
