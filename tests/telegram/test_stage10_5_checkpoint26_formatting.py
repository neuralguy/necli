import importlib
from types import SimpleNamespace


def test_format_assistant_escapes_untrusted_text_without_converter(monkeypatch):
    mirror = importlib.import_module("necli.interfaces.telegram.event_mirror")
    monkeypatch.setattr(mirror, "telegram_format", None)
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    result = mirror.format_assistant(
        text="<b>not safe</b> & stuff", cancelled=False, settings=settings
    )
    assert result == "&lt;b&gt;not safe&lt;/b&gt; &amp; stuff"


def test_format_assistant_converter_and_header_still_supported(monkeypatch):
    mirror = importlib.import_module("necli.interfaces.telegram.event_mirror")
    monkeypatch.setattr(mirror, "telegram_format", lambda *, text: f"converted: {text}")
    settings = SimpleNamespace(get=lambda *, key, default=None: True)
    assert (
        mirror.format_assistant(text="text", cancelled=False, settings=settings)
        == "🤖 <b>Assistant</b>\nconverted: text"
    )
