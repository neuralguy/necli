import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands import onboarding
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


class Settings:
    def __init__(self, **values):
        self.values = dict(values)
        self.writes = []

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value
        self.writes.append((key, value))


def test_completion_flag_is_scoped_to_explicit_settings():
    first = Settings()
    second = Settings(onboarded=False)
    assert onboarding.needs_onboarding(settings=first)
    assert onboarding.needs_onboarding(settings=second)
    onboarding.mark_onboarded(settings=first)
    assert not onboarding.needs_onboarding(settings=first)
    assert onboarding.needs_onboarding(settings=second)
    assert second.writes == []


def test_language_choice_is_not_shared_between_interleaved_invocations(monkeypatch):
    first = Settings(language="en")
    second = Settings(language="ru")
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    started = asyncio.Event()
    running = 0
    observed = []

    async def select_menu(**kwargs):
        nonlocal running
        observed.append(kwargs["items"])
        running += 1
        if running == 2:
            started.set()
        await asyncio.wait_for(started.wait(), timeout=2)
        return 1 if kwargs["items"][1]["active"] is False else 0

    ui = SimpleNamespace(select_menu=select_menu)

    async def run(settings):
        with use_ui_settings(settings=settings):
            return await onboarding._step_language(settings=settings, ui=ui)

    # asyncio.gather needs a running loop; create it explicitly for Python 3.13.
    async def concurrently():
        return await asyncio.gather(run(first), run(second))

    result = asyncio.run(concurrently())
    assert result == [(False, 1), (False, 0)]
    assert first.values["language"] == "ru"
    assert second.values["language"] == "en"
    assert first.writes == [("language", "ru")]
    assert second.writes == [("language", "en")]
    assert observed[0][0]["active"] is True
    assert observed[1][1]["active"] is True


def test_cancel_language_has_no_implicit_persistent_write(monkeypatch):
    settings = Settings(language="ru")
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)

    async def cancel(**kwargs):
        return None

    ui = SimpleNamespace(select_menu=cancel)
    with pytest.raises(EOFError):
        asyncio.run(onboarding._step_language(settings=settings, ui=ui))
    assert settings.writes == []


def test_provider_activation_writes_both_fields_to_correct_invocation():
    first = Settings()
    second = Settings(active_api="untouched")
    service = SimpleNamespace(
        get_provider=lambda **kw: SimpleNamespace(default_model="chosen", models=[])
    )
    onboarding._activate_provider(provider_id="one", providers=service, settings=first)
    assert first.writes == [("active_api", "one"), ("active_api_model", "chosen")]
    assert second.writes == []
    assert second.values["active_api"] == "untouched"


def test_provider_without_model_never_marks_itself_active():
    settings = Settings(active_api="previous", active_api_model="working")
    service = SimpleNamespace(
        get_provider=lambda **kw: SimpleNamespace(default_model=None, models=[])
    )
    onboarding._activate_provider(provider_id="empty", providers=service, settings=settings)
    assert settings.writes == []
    assert settings.values["active_api"] == "previous"


def test_startup_fallback_does_not_create_placeholder():
    """Keep skipped setup without an active provider at startup"""
    settings = Settings()
    service = SimpleNamespace(list_providers=lambda: [])
    onboarding._ensure_default_provider(providers=service, settings=settings)
    assert settings.writes == []


def test_flow_keeps_both_settings_unfinished_on_cancel(monkeypatch):
    first = Settings()
    second = Settings()

    async def interrupt(**kwargs):
        raise EOFError()

    monkeypatch.setattr(onboarding, "_step_language", interrupt)
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    monkeypatch.setattr(onboarding, "print_static", lambda **kw: None)
    asyncio.run(onboarding.run_onboarding_async(providers=object(), settings=first, ui=object()))
    assert first.writes == []
    assert second.writes == []


def test_flow_passes_same_settings_to_all_steps(monkeypatch):
    settings = Settings()
    seen = []

    async def language(*, start, settings, ui):
        seen.append(("language", settings))
        return False, 0

    async def theme(*, start, ui, settings):
        seen.append(("theme", None))
        return False, 0

    async def provider(*, start, settings, providers, ui):
        seen.append(("provider", settings))
        return False, 0

    monkeypatch.setattr(onboarding, "_step_language", language)
    monkeypatch.setattr(onboarding, "_step_theme", theme)
    monkeypatch.setattr(onboarding, "_step_provider", provider)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    asyncio.run(onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object()))
    assert seen == [("language", settings), ("theme", None), ("provider", settings)]
    assert settings.writes == [("onboarded", True)]


def test_unexpected_setup_error_never_marks_onboarding_done(monkeypatch):
    settings = Settings()

    async def broken(*, start, settings, ui):
        raise RuntimeError("renderer is not available")

    monkeypatch.setattr(onboarding, "_step_language", broken)
    with pytest.raises(RuntimeError, match="renderer is not available"):
        asyncio.run(
            onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object())
        )
    assert onboarding.needs_onboarding(settings=settings)
    assert settings.writes == []


def test_async_onboarding_runs_inside_active_event_loop(monkeypatch):
    settings = Settings()

    async def lang(*, start, settings, ui):
        return False, 0

    async def theme(*, start, ui, settings):
        await asyncio.sleep(0)
        return False, 0

    async def provider(*, start, settings, providers, ui):
        return False, 0

    monkeypatch.setattr(onboarding, "_step_language", lang)
    monkeypatch.setattr(onboarding, "_step_theme", theme)
    monkeypatch.setattr(onboarding, "_step_provider", provider)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    asyncio.run(onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object()))
    assert settings.writes == [("onboarded", True)]
