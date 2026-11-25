import asyncio
from types import SimpleNamespace

from necli.core.models.providers import ModelConfigurationView, ProviderDescriptor, ProviderView
from necli.interfaces.cli.commands import mentor


class LocalSettings:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def frontend(settings):
    model = ModelConfigurationView(
        provider_id="local",
        model_id="fast",
        display_name="Fast",
        context_window=2048,
        input_price=0,
        output_price=0,
    )
    provider = ProviderView(
        descriptor=ProviderDescriptor(id="local", name="Local"),
        enabled=True,
        base_url="https://unused.invalid",
        models=(model,),
        default_model="fast",
        streaming=True,
        prompt_cache=False,
        prompt_cache_default=False,
        authenticated=True,
        status="ready",
    )
    providers = SimpleNamespace(
        get_provider=lambda *, provider_id: provider if provider_id == "local" else None,
        list_providers=lambda: (provider,),
        usage=lambda *, provider_id: SimpleNamespace(values={}),
    )
    return SimpleNamespace(settings=settings, providers=providers)


def test_mentor_saved_model_is_local_to_each_frontend():
    selected = frontend(LocalSettings(mentor_provider="local", mentor_model="fast"))
    other = frontend(LocalSettings(mentor_provider="missing", mentor_model="fast"))

    assert mentor._resolve_saved_model(services=selected) == ("local", "fast", "Local / Fast")
    assert mentor._resolve_saved_model(services=other) is None
    assert mentor._available_models(services=other, ui=SimpleNamespace(settings=LocalSettings(**{"symbols.separator": " · "})))[0][0].model_id == "fast"


def test_mentor_configuration_uses_scoped_ui_and_settings(monkeypatch):
    primary_settings = LocalSettings(active_api="local", mentor_instructions="Keep these instructions")
    other_settings = LocalSettings(active_api="", mentor_instructions="unrelated")
    services = frontend(primary_settings)
    shell = object()
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kw: key), settings=LocalSettings(**{"symbols.separator": " · "}))
    received = []

    async def pick_model(**kwargs):
        received.append(("model", kwargs))
        return 0

    monkeypatch.setattr(mentor, "select_api_model_menu", pick_model)

    result = asyncio.run(mentor.configure_mentor(services=services, shell=shell, ui=ui))

    assert result == mentor.Mentor(provider_id="local", model_id="fast", model_label="Local / Fast")
    assert primary_settings.values == {
        "active_api": "local",
        "mentor_provider": "local",
        "mentor_model": "fast",
        "mentor_instructions": "Keep these instructions",
    }
    assert other_settings.values == {"active_api": "", "mentor_instructions": "unrelated"}
    assert [kind for kind, _ in received] == ["model"]
    assert received[0][1]["catalog"] is True
    assert all(args["shell"] is shell and args["ui"] is ui for _, args in received)


def test_cancel_mentor_configuration_does_not_change_settings(monkeypatch):
    settings = LocalSettings(active_api="local")
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **kw: key), settings=LocalSettings(**{"symbols.separator": " · "}))

    async def cancel_menu(**kwargs):
        return None

    monkeypatch.setattr(mentor, "select_api_model_menu", cancel_menu)
    result = asyncio.run(
        mentor.configure_mentor(services=frontend(settings), shell=object(), ui=ui)
    )
    assert result is None
    assert settings.values == {"active_api": "local"}
