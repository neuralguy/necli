import asyncio
from types import SimpleNamespace

from necli.application.autoprune_policy import AutoprunePolicy
from necli.core.models.providers import ModelCapabilities, PromptCacheCapability
from necli.interfaces.cli.commands.maintenance_tasks import (
    _autoprune_profile,
    _context_window,
    _maybe_auto_compress,
)


class Settings:
    def __init__(self, **values):
        self.values = dict(values)

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def state_for(*, settings, context_window=128_000, capabilities=None, used=950):
    model = SimpleNamespace(model_id="shared-name", context_window=context_window)
    providers = SimpleNamespace(
        get_provider=lambda *, provider_id: SimpleNamespace(models=(model,))
    )
    services = SimpleNamespace(
        settings=settings,
        providers=providers,
        diagnostics=SimpleNamespace(record=lambda **kwargs: None),
    )
    session = SimpleNamespace(
        id="one",
        message_count=1,
        context_tokens=used,
        compression_round_count=0,
        messages=["a", "b"],
        tail_split_index=lambda *, keep_recent_rounds: 1,
    )
    maintenance = SimpleNamespace(compression_source=lambda *, session, tail_index: "history")
    return SimpleNamespace(
        frontend_services=services,
        agent_run=SimpleNamespace(
            conversation=SimpleNamespace(capabilities=capabilities or ModelCapabilities())
        ),
        cur_model="same display label",
        session=session,
        frontend_maintenance=maintenance,
        _last_compress_round=0,
        _round_compress_rounds=0,
        _round_compress_task=None,
        _round_compress_pending=None,
    )


def test_profile_respects_run_settings_cache_capability_and_legacy_fallback():
    cache_model = ModelCapabilities(prompt_cache=PromptCacheCapability.EXPLICIT)
    a = state_for(
        settings=Settings(autoprune_enabled=True, autoprune_safety_compress_mode="all"),
        capabilities=cache_model,
    )
    b = state_for(
        settings=Settings(autoprune_enabled=True, autoprune_safety_compress_mode="no_cache"),
        capabilities=cache_model,
    )
    assert _autoprune_profile(state=a) == "all"
    assert _autoprune_profile(state=b) is None
    a.frontend_services.settings.set_value(key="autoprune_enabled", value=False)
    assert _autoprune_profile(state=a) is None
    no_cache = ModelCapabilities(prompt_cache=PromptCacheCapability.NONE)
    assert AutoprunePolicy(settings=b.frontend_services.settings).applies(
        "autoprune_safety_compress", no_cache
    )
    assert (
        AutoprunePolicy(
            settings=Settings(autoprune_safety_compress_mode="not-valid")
        ).feature_profile("autoprune_safety_compress")
        == "all"
    )
    policy = AutoprunePolicy(settings=Settings(autoprune_safety_percent=87))
    assert policy.profile_get(profile="all", key="autoprune_safety_percent", default=90) == 87


def test_context_window_comes_from_provider_of_current_run():
    a = state_for(
        settings=Settings(active_api="first", active_api_model="shared-name"), context_window=1000
    )
    b = state_for(
        settings=Settings(active_api="second", active_api_model="shared-name"), context_window=2000
    )
    assert _context_window(state=a) == 1000
    assert _context_window(state=b) == 2000


def test_background_compress_trigger_respects_per_run_threshold(monkeypatch):
    from necli.interfaces.cli.commands import maintenance_tasks as module

    seen = []

    async def generate(**kwargs):
        seen.append(kwargs["state"])

    monkeypatch.setattr(module, "_generate_round_compress", generate)
    monkeypatch.setattr(module, "_static", lambda **kwargs: None)
    config = dict(
        autoprune_safety_compress=True,
        autoprune_compress_every_rounds=100,
        autoprune_compress_at_tokens=1_000_000,
        autoprune_safety_percent=90,
        active_api="provider",
        active_api_model="shared-name",
    )
    a = state_for(settings=Settings(**config), context_window=1000)
    b = state_for(settings=Settings(**config), context_window=2000)

    async def run():
        await _maybe_auto_compress(a)  # 95% of 1000: starts
        await _maybe_auto_compress(b)  # 47.5% of 2000: does not start
        assert a._round_compress_task is not None
        assert b._round_compress_task is None
        await a._round_compress_task

    asyncio.run(run())
    assert seen == [a]


def test_menu_writes_only_to_selected_settings(monkeypatch):
    from necli.interfaces.cli.commands.menus import autoprune as menu

    first = Settings(autoprune_enabled=True)
    second = Settings(autoprune_enabled=True)
    fake_shell = object()
    ui = SimpleNamespace(
        localization=SimpleNamespace(t=lambda *, key, **values: key), settings=first
    )
    diagnostics = SimpleNamespace(record=lambda **kwargs: None)
    choices = iter([0, 1, 1, None, None])

    async def card_menu(*, shell, ui, **kwargs):
        assert shell is fake_shell
        return next(choices)

    monkeypatch.setattr(menu, "card_menu", card_menu)

    async def run():
        await menu.autoprune_interactive(
            settings=first, shell=fake_shell, ui=ui, diagnostics=diagnostics
        )

    asyncio.run(run())
    assert first.values["autoprune_enabled"] is False
    assert first.values["autoprune_file_dedup_mode"] == "no_cache"
    assert second.values == {"autoprune_enabled": True}


def test_menu_edit_uses_explicit_overlay_scope(monkeypatch):
    from necli.interfaces.cli.commands.menus import autoprune as menu

    settings = Settings(autoprune_all_safety_percent=90)
    shell = object()
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **values: key))

    async def ask_text(*, shell: object, ui: object, validate, **kwargs):
        assert shell is expected_shell and ui is expected_ui
        assert validate("101")
        assert not validate("85")
        return "85"

    expected_shell, expected_ui = shell, ui
    monkeypatch.setattr(menu.overlays, "ask_text", ask_text)
    asyncio.run(
        menu._edit_parameter(
            profile="all",
            key="autoprune_safety_percent",
            label_key="label",
            default=90,
            maximum=100,
            policy=AutoprunePolicy(settings=settings),
            settings=settings,
            shell=shell,
            ui=ui,
            diagnostics=SimpleNamespace(record=lambda **kwargs: None),
        )
    )
    assert settings.get(key="autoprune_all_safety_percent") == 85
