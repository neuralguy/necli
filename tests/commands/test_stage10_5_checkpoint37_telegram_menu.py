import asyncio
from types import SimpleNamespace

import pytest

from necli.application.telegram_pool import TelegramPoolService
from necli.infrastructure.persistence.telegram_pool import SqliteTelegramPool
from necli.interfaces.cli.commands.menus import telegram as menu
from necli.interfaces.shared.localization import Localization


class Settings:
    """Provide explicit preferences to Telegram menu tests"""

    def __init__(self):
        """Initialize empty settings"""
        self.values = {}

    def get(self, *, key, default=None):
        """Read one preference"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Store one preference"""
        self.values[key] = value


class Diagnostics:
    """Collect menu errors without global logging"""

    def __init__(self):
        """Initialize empty diagnostics"""
        self.events = []

    def record(self, **kwargs):
        """Record one menu event"""
        self.events.append(kwargs)


def dependencies(*, tmp_path, instance_id):
    """Compose a menu with a real shared catalog and small shell adapter"""
    settings = Settings()
    ui = SimpleNamespace(settings=settings, localization=Localization(settings=settings))
    service = TelegramPoolService(
        repository=SqliteTelegramPool(directory=tmp_path), instance_id=instance_id,
        pid=1, workdir=f"/work/{instance_id}",
    )
    shell = SimpleNamespace(overlay_buffer=SimpleNamespace(text=""), overlay_budget=lambda: 30, invalidate=lambda: None, print_block=lambda **kwargs: None)
    bridge = SimpleNamespace(pool=service, enabled=False, pool_status="tg.pool_disabled", services=SimpleNamespace(settings=settings), active_bot_id=None)
    return settings, ui, shell, bridge


async def test_live_menu_updates_external_ownership_and_preserves_selection(tmp_path):
    """Update an already open catalog after another instance claims a bot"""
    _settings, ui, shell, bridge = dependencies(tmp_path=tmp_path, instance_id="first")
    bridge.pool.save(token="123:secret", name="one", chat_id="9")
    bridge.pool.save(token="456:secret", name="two", chat_id="9")
    overlay = menu.TelegramPoolMenu(bridge=bridge, shell=shell, ui=ui)
    overlay.selected = 5
    other = dependencies(tmp_path=tmp_path, instance_id="second")[3]
    lease = other.pool.acquire(bot_id=456)
    task = asyncio.create_task(coro=overlay.refresh())

    try:
        await asyncio.sleep(delay=1.1)
        assert overlay.items[overlay.selected]["id"] == 456
        assert "second" in overlay.items[overlay.selected]["hint"]
        assert "another instance" in overlay.items[overlay.selected]["badge"]
        lease.release()
        await asyncio.sleep(delay=1.1)
        assert overlay.items[overlay.selected]["badge"] == "Free"
    finally:
        lease.release()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task


async def test_overlay_choice_maps_live_identity_and_stops_refresh(tmp_path, bound_ui_settings):
    """Exercise the overlay contract without leaving a refresh task behind"""
    _settings, ui, shell, bridge = dependencies(tmp_path=tmp_path, instance_id="first")
    ui.settings = bound_ui_settings
    bridge.pool.save(token="123:secret", name="one", chat_id="9")

    async def run_overlay(*, overlay):
        """Attach a selected menu and return its original item index"""
        assert overlay.shell is shell
        overlay.render(width=100)
        return 4

    shell.run_overlay = run_overlay
    overlay = menu.TelegramPoolMenu(bridge=bridge, shell=shell, ui=ui)
    assert await overlay.choose() == 123
    assert not any(task.get_name() == "telegram-pool-menu" for task in asyncio.all_tasks())


async def test_menu_toggle_and_claim_apply_to_current_bridge(tmp_path, monkeypatch):
    """Apply enablement directly instead of returning a delayed slash transition"""
    settings, ui, shell, bridge = dependencies(tmp_path=tmp_path, instance_id="first")
    choices = iter(("toggle", "claim", None))
    calls = []

    async def choose(self):
        """Return deterministic menu actions"""
        return next(choices)

    async def set_enabled(*, enabled):
        """Record this instance's transport action"""
        calls.append(enabled)
        bridge.enabled = enabled
        return True, "ok"

    bridge.set_enabled = set_enabled
    monkeypatch.setattr(target=menu.TelegramPoolMenu, name="choose", value=choose)
    await menu.telegram_interactive(bridge=bridge, settings=settings, shell=shell, ui=ui, diagnostics=Diagnostics())
    assert calls == [True, True]


async def test_add_bot_and_discovery_are_bound_to_catalog(tmp_path, monkeypatch):
    """Save credentials and discovered chat while holding exclusive ownership"""
    settings, ui, shell, bridge = dependencies(tmp_path=tmp_path, instance_id="first")
    entered = iter(("123:secret", "one", ""))

    async def ask_text(**kwargs):
        """Supply bot fields through the existing overlay contract"""
        assert kwargs["shell"] is shell
        return next(entered)

    async def card_menu(**kwargs):
        """Select the discovery action"""
        return 2

    async def discover(token, **kwargs):
        """Check the bot is owned throughout discovery"""
        assert bridge.pool.list_bots()[0].occupied
        assert token == "123:secret"
        return -42

    monkeypatch.setattr(target=menu.overlays, name="ask_text", value=ask_text)
    await menu._edit_bot(bot=None, bridge=bridge, shell=shell, ui=ui)
    monkeypatch.setattr(target=menu, name="card_menu", value=card_menu)
    monkeypatch.setattr(target=menu, name="_discover_chat_id", value=discover)
    await menu._bot_menu(bot_id=123, bridge=bridge, shell=shell, ui=ui)
    assert bridge.pool.list_bots()[0].bot.chat_id == -42
    assert not bridge.pool.list_bots()[0].occupied
    assert settings.values == {}


async def test_stale_selection_cannot_discover_occupied_bot(tmp_path, monkeypatch):
    """Recheck ownership when another process claims after rendering"""
    _settings, ui, shell, bridge = dependencies(tmp_path=tmp_path, instance_id="first")
    bridge.pool.save(token="123:secret", name="one", chat_id="9")
    other = dependencies(tmp_path=tmp_path, instance_id="second")[3]
    lease = None

    async def card_menu(**kwargs):
        """Claim the entry after its action menu was constructed"""
        nonlocal lease
        lease = other.pool.acquire(bot_id=123)
        return 2

    monkeypatch.setattr(target=menu, name="card_menu", value=card_menu)

    try:
        with pytest.raises(RuntimeError, match="another instance"):
            await menu._bot_menu(bot_id=123, bridge=bridge, shell=shell, ui=ui)
    finally:
        lease.release()


async def test_slash_route_applies_menu_without_dead_toggle(monkeypatch):
    """Pass current dependencies and avoid an obsolete slash transition"""
    from necli.interfaces.cli.commands.definitions import interactive

    recorded = []

    async def fake_interactive(**kwargs):
        """Record the exact session dependencies"""
        recorded.append(kwargs)

    monkeypatch.setattr(target=interactive, name="telegram_interactive", value=fake_interactive)
    context = SimpleNamespace(
        telegram_bridge=object(), services=SimpleNamespace(settings=object(), diagnostics=object()),
        shell=SimpleNamespace(ui=object()),
    )
    result = await interactive.telegram(context=context)
    assert recorded[0]["bridge"] is context.telegram_bridge
    assert recorded[0]["settings"] is context.services.settings
