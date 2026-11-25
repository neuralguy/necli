import asyncio
from types import SimpleNamespace

from necli.interfaces.cli.commands import onboarding


class Settings:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def test_step_provider_creates_template_and_requests_api_key(monkeypatch):
    """Create a selected template and request credentials according to capabilities"""
    template = SimpleNamespace(
        id="provider",
        name="Provider",
        base_url="https://provider.invalid",
        onboarding_order=0,
        capabilities=SimpleNamespace(auth_kind="api_key"),
    )
    calls = []
    service = SimpleNamespace(
        templates=lambda: (template,),
        execute=lambda **kwargs: calls.append(kwargs),
        list_providers=lambda: (SimpleNamespace(descriptor=SimpleNamespace(id="provider")),),
        get_provider=lambda **kwargs: SimpleNamespace(default_model="model", models=()),
    )
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kwargs: None)
    monkeypatch.setattr(onboarding, "theme_color", lambda **kwargs: "green")
    monkeypatch.setattr(onboarding, "current_ui_settings", lambda: SimpleNamespace(get=lambda **kwargs: "✓"))
    ui = SimpleNamespace(select_menu=_resolved(0))
    monkeypatch.setattr(onboarding, "print_static", lambda **kwargs: None)
    credentials = []
    monkeypatch.setattr(onboarding, "_ask_api_key", _record_async(credentials))
    monkeypatch.setattr(onboarding, "_activate_provider", lambda **kwargs: None)

    result = asyncio.run(onboarding._step_provider(providers=service, settings=Settings(), ui=ui))

    assert result == (False, 0)
    assert calls[0]["command"].action == "template_create"
    assert calls[0]["command"].values == {"template_id": "provider"}
    assert credentials == [
        {"provider_id": "provider", "name": "Provider", "providers": service, "ui": ui}
    ]


def test_step_provider_authenticates_oauth_capability(monkeypatch):
    """Use template authentication capability instead of a provider ID branch"""
    template = SimpleNamespace(
        id="oauth-provider",
        name="OAuth Provider",
        base_url="https://oauth.invalid",
        onboarding_order=0,
        capabilities=SimpleNamespace(auth_kind="oauth"),
    )
    service = SimpleNamespace(
        templates=lambda: (template,),
        execute=lambda **kwargs: None,
        list_providers=lambda: (SimpleNamespace(descriptor=SimpleNamespace(id="oauth-provider")),),
        get_provider=lambda **kwargs: SimpleNamespace(default_model="model", models=()),
    )
    monkeypatch.setattr(onboarding, "_show_hero", lambda **kwargs: None)
    monkeypatch.setattr(onboarding, "theme_color", lambda **kwargs: "green")
    monkeypatch.setattr(onboarding, "current_ui_settings", lambda: SimpleNamespace(get=lambda **kwargs: "✓"))
    ui = SimpleNamespace(select_menu=_resolved(0))
    monkeypatch.setattr(onboarding, "print_static", lambda **kwargs: None)
    calls = []
    monkeypatch.setattr(onboarding, "_ask_oauth_login", _record_async(calls))
    monkeypatch.setattr(onboarding, "_activate_provider", lambda **kwargs: None)

    result = asyncio.run(onboarding._step_provider(providers=service, settings=Settings(), ui=ui))

    assert result == (False, 0)
    assert calls == [{"provider_id": "oauth-provider", "providers": service}]


def _resolved(value):
    """Return an async test stub that resolves to one value"""

    async def resolve(**kwargs):
        return value

    return resolve


def _record_async(collection):
    """Return an async stub that records its keyword arguments"""

    async def record(**kwargs):
        collection.append(kwargs)

    return record
