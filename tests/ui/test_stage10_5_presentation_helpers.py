from types import SimpleNamespace

from rich.text import Text

from necli.interfaces.cli.ui import clipboard_copy, terminal_title, text_styles


def test_text_style_helpers_preserve_markup_and_count():
    """Check the pure text helpers produce the expected styled text"""
    count = text_styles.styled_count_text("Items: 12", 12, number_style="bold")
    markdown = text_styles.inline_markdown_text("**bold** and `code`", code_style="cyan")

    assert isinstance(count, Text)
    assert count.plain == "Items: 12"
    assert count.spans[0].start == 7
    assert markdown.plain == "bold and code"


def test_terminal_title_boundary_output(monkeypatch):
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
