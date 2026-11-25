import asyncio

import pytest

from necli.interfaces.cli.ui.agent.shell_scope import bind_shell, get_shell, reset_shell
from necli.interfaces.cli.ui.configuration.i18n import get_lang
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render, use_ui_settings


class LocalSettings:
    def __init__(self, language: str, symbol: str):
        self.values = {
            "language": language,
            "symbols.thinking_emoji": symbol,
            "tools": {"_default": {}},
            "tool_categories": {},
        }

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


@pytest.mark.parametrize("language,symbol", [("ru", "R"), ("en", "E")])
def test_scoped_renderer_settings(language, symbol):
    settings = LocalSettings(language, symbol)
    with use_ui_settings(settings=settings):
        assert get_lang() == language
        assert ui_for_render().get("symbols.thinking_emoji") == symbol
        assert ui_for_render().tool("read")["label"] == "Read"


def test_scoped_renderer_settings_restores_after_exception():
    first = LocalSettings("ru", "first")
    second = LocalSettings("en", "second")
    with use_ui_settings(settings=first):
        assert get_lang() == "ru"
        with pytest.raises(ValueError):
            with use_ui_settings(settings=second):
                assert get_lang() == "en"
                raise ValueError("abort")
        assert get_lang() == "ru"


def test_simultaneous_shell_and_renderer_scopes():
    async def run(label: str):
        shell = object()
        with use_ui_settings(settings=LocalSettings("ru" if label == "a" else "en", label)):
            token = bind_shell(shell=shell)
            try:
                await asyncio.sleep(0)
                assert get_shell() is shell
                return (get_lang(), ui_for_render().get("symbols.thinking_emoji"))
            finally:
                reset_shell(token=token)

    async def both():
        return await asyncio.gather(run("a"), run("b"))

    assert asyncio.run(both()) == [("ru", "a"), ("en", "b")]


def test_unbound_renderer_uses_defaults_but_cannot_write_configuration():
    from necli.interfaces.cli.ui.configuration.i18n import set_lang

    assert get_lang() == "en"
    assert ui_for_render().get("symbols.thinking_emoji", default="fallback") == "fallback"
    with pytest.raises(RuntimeError, match="explicitly bound"):
        set_lang("ru")
