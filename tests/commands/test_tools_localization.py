from functools import partial
from types import SimpleNamespace

import pytest

from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.interfaces.cli.commands.menus.tools import _tool_description
from necli.interfaces.shared.localization import t
from necli.resources.bundle.locales import EN, RU


@pytest.mark.parametrize(argnames="language,translations", argvalues=[("en", EN), ("ru", RU)])
def test_builtin_tool_descriptions_are_localized(language, translations):
    """Cover every registered builtin without relying on English fallback"""
    ui = SimpleNamespace(localization=SimpleNamespace(t=partial(t, language=language)))

    for registration in create_builtin_tool_registry().values():
        descriptor = registration.descriptor
        key = f"tools.description.{descriptor.name}"
        assert key in translations
        assert _tool_description(
            tool={"name": descriptor.name, "description": "untranslated fallback"}, ui=ui
        ) == translations[key]


def test_external_tool_description_keeps_its_provider_text():
    """Preserve descriptions supplied by dynamic integrations"""
    ui = SimpleNamespace(localization=SimpleNamespace(t=partial(t, language="ru")))
    assert _tool_description(
        tool={"name": "external_tool", "description": "Provider description"}, ui=ui
    ) == "Provider description"
