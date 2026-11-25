import asyncio
from types import SimpleNamespace

import pytest

from necli.core.models.providers import ProviderCapabilities, ProviderCommand, ProviderTemplate
from necli.interfaces.cli.commands import onboarding
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


class Settings:
    def __init__(self, **values):
        """Store initial settings and track writes"""
        self.values = dict(values)
        self.writes = []

    def get(self, *, key, default=None):
        """Read a setting with a default"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Store and record a setting"""
        self.values[key] = value
        self.writes.append((key, value))


class Providers:
    def __init__(self):
        """Track provider commands and configured providers"""
        self.commands = []
        self.configured = {}

    def templates(self):
        """Return templates with varied onboarding eligibility"""
        return (
            ProviderTemplate(id="later", name="Later", provider_type="api", api_format="chat", onboarding_order=3),
            ProviderTemplate(id="oauth", name="OAuth", provider_type="api", api_format="chat", capabilities=ProviderCapabilities(auth_kind="oauth"), onboarding_order=0),
            ProviderTemplate(id="hidden", name="Hidden", provider_type="api", api_format="chat"),
            ProviderTemplate(id="first", name="First", provider_type="api", api_format="chat", onboarding_order=1),
        )

    def list_providers(self):
        """Return configured providers"""
        return list(self.configured.values())

    def execute(self, *, command):
        """Record a template creation and configure its provider"""
        self.commands.append(command)
        assert command.action == "template_create"
        assert command.values == {"template_id": command.provider_id}
        self.configured[command.provider_id] = SimpleNamespace(
            descriptor=SimpleNamespace(id=command.provider_id), default_model="default-model", models=[]
        )

    def get_provider(self, *, provider_id):
        """Look up a configured provider"""
        return self.configured.get(provider_id)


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
        """Synchronize both menus and choose the other language"""
        nonlocal running
        observed.append(kwargs["items"])
        running += 1
        if running == 2:
            started.set()

        await asyncio.wait_for(started.wait(), timeout=2)
        return 1 if kwargs["items"][1]["active"] is False else 0

    ui = SimpleNamespace(select_menu=select_menu)

    async def run(settings):
        """Run the language step with scoped settings"""
        with use_ui_settings(settings=settings):
            return await onboarding._step_language(settings=settings, ui=ui)

    # asyncio.gather needs a running loop; create it explicitly for Python 3.13.
    async def concurrently():
        """Run both language steps together"""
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
        """Cancel the language menu"""
        return None

    ui = SimpleNamespace(select_menu=cancel)
    result = asyncio.run(onboarding._step_language(start=1, settings=settings, ui=ui))
    assert result == (False, 1)
    assert settings.values == {"language": "ru"}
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


def test_startup_fallback_creates_and_activates_first_non_oauth_template():
    settings = Settings(language="ru")
    other = Settings(active_api="untouched")
    service = Providers()
    onboarding._ensure_default_provider(providers=service, settings=settings)
    assert service.commands == [
        ProviderCommand(provider_id="first", action="template_create", values={"template_id": "first"})
    ]
    assert list(service.configured) == ["first"]
    assert settings.values == {"language": "ru", "active_api": "first", "active_api_model": "default-model"}
    assert settings.writes == [("active_api", "first"), ("active_api_model", "default-model")]
    assert other.values == {"active_api": "untouched"}
    assert other.writes == []


def test_cancelled_flow_creates_fallback_and_marks_onboarding_complete(monkeypatch):
    settings = Settings(language="ru")
    other = Settings(onboarded=False)
    service = Providers()

    async def interrupt(**kwargs):
        """Simulate an interrupted onboarding flow"""
        raise EOFError()

    monkeypatch.setattr(onboarding, "_step_language", interrupt)
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kw: None)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    monkeypatch.setattr(onboarding, "print_static", lambda **kw: None)
    asyncio.run(onboarding.run_onboarding_async(providers=service, settings=settings, ui=object()))
    assert service.commands == [
        ProviderCommand(provider_id="first", action="template_create", values={"template_id": "first"})
    ]
    assert settings.values == {
        "language": "ru", "active_api": "first", "active_api_model": "default-model", "onboarded": True
    }
    assert settings.writes == [
        ("active_api", "first"), ("active_api_model", "default-model"), ("onboarded", True)
    ]
    assert not onboarding.needs_onboarding(settings=settings)
    assert other.values == {"onboarded": False}
    assert other.writes == []


def test_flow_passes_same_settings_to_all_steps(monkeypatch):
    settings = Settings()
    seen = []

    async def language(*, start, settings, ui):
        """Record settings passed to the language step"""
        seen.append(("language", settings))
        return False, 0

    async def theme(*, start, ui, settings):
        """Record settings passed to the theme step"""
        seen.append(("theme", settings))
        return False, 0

    async def provider(*, start, settings, providers, ui):
        """Record settings passed to the provider step"""
        seen.append(("provider", settings))
        return False, 0

    monkeypatch.setattr(onboarding, "_step_language", language)
    monkeypatch.setattr(onboarding, "_step_theme", theme)
    monkeypatch.setattr(onboarding, "_step_provider", provider)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    asyncio.run(onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object()))
    assert seen == [("language", settings), ("theme", settings), ("provider", settings)]
    assert settings.writes == [("onboarded", True)]


def test_unexpected_setup_error_never_marks_onboarding_done(monkeypatch):
    settings = Settings()

    async def broken(*, start, settings, ui):
        """Simulate a renderer failure"""
        raise RuntimeError("renderer is not available")

    monkeypatch.setattr(onboarding, "_step_language", broken)
    with pytest.raises(RuntimeError, match="renderer is not available"):
        asyncio.run(
            onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object())
        )
    assert onboarding.needs_onboarding(settings=settings)
    assert settings.writes == []


def test_fallback_error_never_marks_onboarding_done(monkeypatch):
    settings = Settings()
    service = Providers()

    async def interrupt(**kwargs):
        """Simulate an interrupted onboarding flow"""
        raise EOFError()

    def broken(*, command):
        """Simulate a provider creation failure"""
        raise RuntimeError("provider creation failed")

    monkeypatch.setattr(onboarding, "_step_language", interrupt)
    monkeypatch.setattr(onboarding, "print_static", lambda **kw: None)
    monkeypatch.setattr(service, "execute", broken)
    with pytest.raises(RuntimeError, match="provider creation failed"):
        asyncio.run(onboarding.run_onboarding_async(providers=service, settings=settings, ui=object()))
    assert onboarding.needs_onboarding(settings=settings)
    assert settings.writes == []
    assert service.configured == {}


def test_async_onboarding_runs_inside_active_event_loop(monkeypatch):
    settings = Settings()

    async def lang(*, start, settings, ui):
        """Complete the language step"""
        return False, 0

    async def theme(*, start, ui, settings):
        """Yield to the active loop during theme selection"""
        await asyncio.sleep(0)
        return False, 0

    async def provider(*, start, settings, providers, ui):
        """Complete the provider step"""
        return False, 0

    monkeypatch.setattr(onboarding, "_step_language", lang)
    monkeypatch.setattr(onboarding, "_step_theme", theme)
    monkeypatch.setattr(onboarding, "_step_provider", provider)
    monkeypatch.setattr(onboarding, "_clear_screen", lambda: None)
    asyncio.run(onboarding.run_onboarding_async(providers=object(), settings=settings, ui=object()))
    assert settings.writes == [("onboarded", True)]
