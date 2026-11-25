import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.menus import params
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language="ru"):
        self.values = {
            "language": language,
            "symbols.separator": " | ",
            "temperature": 0.8,
            "max_tokens": 1000,
            "stream_idle_timeout": 180,
            "reasoning_effort": "low",
        }

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


class Runtime:
    def __init__(self):
        self.invalidations = 0

    def invalidate_model(self):
        self.invalidations += 1


def make_scope(language="ru"):
    settings = Settings(language)
    runtime = Runtime()
    services = SimpleNamespace(settings=settings, runtime=runtime)
    ui = UiDependencies(
        localization=Localization(settings=settings),
        settings=settings,
        display=SimpleNamespace(),
    )
    return services, ui, object()


def test_cancel_uses_run_locale_and_bound_shell(monkeypatch):
    services, ui, shell = make_scope("ru")
    seen = []

    async def choose(**kwargs):
        seen.append(kwargs)
        return None

    monkeypatch.setattr(target=params.overlays, name="settings_menu", value=choose)
    asyncio.run(params.params_interactive(services=services, ui=ui, shell=shell))
    assert len(seen) == 1
    assert seen[0]["shell"] is shell
    assert seen[0]["ui"] is ui
    assert seen[0]["title"] == ui.localization.t(key="params.title")
    assert seen[0]["items"][0]["label"] == ui.localization.t(key="params.temperature")
    assert services.runtime.invalidations == 0


@pytest.mark.parametrize(
    "index,raw,setting,expected",
    [
        (0, "off", "temperature", None),
        (0, "1.5", "temperature", 1.5),
        (1, "2048", "max_tokens", 2048),
        (2, "240", "stream_idle_timeout", 240),
    ],
)
def test_edit_parameters_and_invalidation(monkeypatch, index, raw, setting, expected):
    services, ui, shell = make_scope()
    actions = iter([index, None])
    observed = []

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(actions)

    async def ask(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        assert kwargs["validate"](raw) is None
        observed.append(kwargs["label"])
        return raw

    monkeypatch.setattr(target=params.overlays, name="settings_menu", value=choose)
    monkeypatch.setattr(params.overlays, "ask_text", ask)
    asyncio.run(params.params_interactive(services=services, ui=ui, shell=shell))
    assert observed
    assert services.settings.values[setting] == expected
    assert services.runtime.invalidations == 1


def test_reasoning_effort_submenu_binds_both_dependencies(monkeypatch):
    services, ui, shell = make_scope("en")
    actions = iter([3, 4, None])
    seen = []

    async def choose(**kwargs):
        seen.append(kwargs)
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(actions)

    monkeypatch.setattr(target=params.overlays, name="settings_menu", value=choose)
    asyncio.run(params.params_interactive(services=services, ui=ui, shell=shell))
    assert len(seen) == 3
    assert seen[1]["title"] == ui.localization.t(key="params.reasoning_effort_title")
    assert services.settings.values["reasoning_effort"] == "xhigh"
    assert services.runtime.invalidations == 1


@pytest.mark.parametrize("mode,index", [("pro", 4), ("fast", 5)])
@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("initial", [False, True])
def test_mode_toggle_preserves_effort(monkeypatch, language, initial, mode, index):
    """Check both toggle states without changing reasoning effort or the other mode"""
    services, ui, shell = make_scope(language=language)
    services.settings.values.update(pro=True, fast=True)
    services.settings.values[mode] = initial
    actions = iter([index, None])
    seen = []

    async def choose(**kwargs):
        """Capture localized menu state and choose the mode toggle"""
        seen.append(kwargs)
        return next(actions)

    monkeypatch.setattr(target=params.overlays, name="settings_menu", value=choose)
    asyncio.run(params.params_interactive(services=services, ui=ui, shell=shell))
    assert services.settings.values[mode] is not initial
    assert services.settings.values["reasoning_effort"] == "low"

    if mode == "fast":
        assert services.settings.values["pro"] is True
    else:
        assert services.settings.values["fast"] is True

    assert services.runtime.invalidations == 1
    assert seen[0]["items"][index]["hint"] == ui.localization.t(key=f"params.{mode}_hint")
    assert seen[0]["items"][index]["badge"] != seen[1]["items"][index]["badge"]


def test_validation_uses_each_instance_language():
    _, ru, _ = make_scope("ru")
    _, en, _ = make_scope("en")
    assert params._validate_temp("NaN", localization=ru.localization) == ru.localization.t(
        key="params.invalid_number"
    )
    assert params._validate_max_tokens("-10", localization=ru.localization) == ru.localization.t(
        key="params.out_of_range_max"
    )
    assert params._validate_timeout("3601", localization=en.localization) == en.localization.t(
        key="params.out_of_range_timeout"
    )
    assert params._validate_temp("off", localization=en.localization) is None
    assert params._validate_temp("2.1", localization=en.localization) != params._validate_temp(
        "2.1", localization=ru.localization
    )
