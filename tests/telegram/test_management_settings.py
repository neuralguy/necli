import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.workspace import AgentPreset
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.input import text_listener
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.view_helpers import escape_html


@pytest.fixture
def menu():
    """Dispatch real callbacks and inspect the bot message selected for editing"""
    values = {}
    settings = SimpleNamespace(
        get=lambda *, key, default=None: values.get(key, default),
        set_value=lambda *, key, value: values.update({key: value}),
    )
    localization = Localization(settings=settings)
    bridge = SimpleNamespace(edit_inline_message=AsyncMock(), send_immediate=AsyncMock(return_value=42))
    state = TelegramMenuState(diagnostics=Mock())
    services = SimpleNamespace(settings=settings, runtime=SimpleNamespace(agent_run=SimpleNamespace(context=SimpleNamespace())))

    async def route(data):
        """Dispatch one button through the Telegram callback router"""
        await route_callback(data=data, cb=object(), bridge=bridge, state=state, services=services, localization=localization, subagent_views=None, poll=None, user_prompts=None)

    async def click(*, row):
        """Press one visible button and await the owned task"""
        data = bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard[row][0].callback_data
        await route(data)

        if state.settings_busy:
            await next(iter(state._tasks))

        assert not state.diagnostics.record.called
        return data

    return SimpleNamespace(values=values, settings=settings, services=services, state=state, bridge=bridge, localization=localization, route=route, click=click)


async def test_autoprune_switch_and_scope_update_saved_settings(menu):
    """Use inline controls to change the master switch and copy the selected scope"""
    await menu.route("menu:autoprune")
    stale = await menu.click(row=0)
    await menu.route(stale)
    assert menu.values == {"autoprune_enabled": False}

    await menu.click(row=2)
    await menu.click(row=1)
    assert menu.values == {
        "autoprune_enabled": False,
        "autoprune_no_cache_tool_folding": True,
        "autoprune_no_cache_tool_fold_rounds": 5,
        "autoprune_tool_folding_mode": "no_cache",
    }


async def test_helpers_select_model_and_route_action(menu):
    """Save model routing without changing the primary selection"""
    provider = SimpleNamespace(enabled=True, descriptor=SimpleNamespace(id="api", name="My provider"), models=[SimpleNamespace(model_id="m", display_name="Model")])
    menu.services.providers = SimpleNamespace(list_providers=lambda: [provider], get_provider=lambda *, provider_id: provider)
    await menu.route("menu:helpers")
    await menu.click(row=0)
    await menu.click(row=1)
    await menu.click(row=3)
    await menu.click(row=1)
    assert menu.values == {"helper_provider": "api", "helper_model": "m", "helper_compress": True}


async def test_tools_and_scoped_permissions_apply_service_actions(menu):
    """Toggle a tool and persist a scoped permission from different settings panels"""
    menu.services.tools = Mock()
    menu.services.tools.list_tools.return_value = [{"name": "read", "enabled": True, "description": "Read a file"}]
    menu.services.tools.is_enabled.return_value = True
    menu.services.permissions = Mock()
    menu.services.permissions.get_decision.return_value = "ask"
    menu.services.permissions.get_scope.return_value = None
    await menu.route("menu:tools")
    await menu.click(row=0)
    await menu.click(row=0)
    menu.services.tools.set_enabled.assert_called_once_with(name="read", enabled=False)

    await menu.route("menu:permissions")
    await menu.click(row=2)
    await menu.click(row=1)
    menu.services.permissions.set_decision.assert_called_once_with(tool="read", decision="allow", scope="process")


async def test_mcp_form_accepts_empty_optional_values_inline(menu):
    """Collect text and skip optional fields without forwarding anything to the agent"""
    integrations = menu.services.integrations = Mock()
    integrations.mcp_configs.return_value = []
    integrations.mcp_config.return_value = None
    await menu.route("menu:mcp")
    add = menu.bridge.edit_inline_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    await menu.route(add)
    task = next(iter(menu.state._tasks))

    async def wait_for_step(previous):
        """Yield to the form until it creates the next distinct input future"""
        for _ in range(20):
            pending = menu.state.pending

            if pending is not None and pending is not previous:
                return pending

            await asyncio.sleep(delay=0)

        pytest.fail("The next input prompt did not open")

    pending = None

    for answer in ("example", "node", None, None):
        pending = await wait_for_step(previous=pending)

        if answer is None:
            keyboard = menu.bridge.send_immediate.await_args.kwargs["reply_markup"].inline_keyboard
            await menu.route(keyboard[0][-1].callback_data)
        else:
            assert await text_listener(text=answer, bridge=menu.bridge, state=menu.state, localization=menu.localization)

    await task
    integrations.add_mcp_config.assert_called_once_with(cfg={"id": "example", "command": "node", "args": [], "env": {}, "transport": "stdio", "enabled": True})
    integrations.reconnect_mcp.assert_called_once_with(server_id="example")


async def test_skill_plugin_agent_and_lsp_catalogs_open(menu):
    """Expose the available catalog actions without running external commands"""
    menu.services.runtime.agent_run.context.skills = SimpleNamespace(list=lambda: [])
    menu.services.plugins = SimpleNamespace(list=lambda: [], marketplaces=lambda: [])
    menu.services.presets = SimpleNamespace(list=lambda: [])
    menu.services.integrations = Mock()
    menu.services.integrations.lsp_configs.return_value = []
    menu.services.integrations.auto_diagnostics.return_value = False

    for section, title in (("skills", "skills.title"), ("plugins", "plugin.title"), ("agents", "presets.title"), ("lsp", "lsp.title")):
        await menu.route(f"menu:{section}")
        rendered = menu.bridge.edit_inline_message.await_args.kwargs
        guide = menu.localization.t(key=f"tgm.{section}_guide")
        assert rendered["text"] == f"<b>{menu.localization.t(key=title)}</b>\n\n{escape_html(value=guide)}"
        assert rendered["reply_markup"].inline_keyboard[-1][0].callback_data == "menu:settings"

    await menu.click(row=0)
    menu.services.integrations.set_auto_diagnostics.assert_called_once_with(enabled=True)


async def test_skill_activation_uses_the_current_run(menu):
    """Apply skill activation to the active conversation, not a new skill service"""
    skills = menu.services.runtime.agent_run.context.skills = Mock()
    skill = SimpleNamespace(name="review", description="Review changes", body="Inspect the diff")
    skills.list.return_value = [skill]
    skills.load.return_value = skill
    skills.is_active.return_value = False
    skills.is_user.return_value = False
    await menu.route("menu:skills")
    await menu.click(row=1)
    await menu.click(row=0)
    skills.activate.assert_called_once_with(name="review")


async def test_agent_effort_keeps_model_and_tools(menu):
    """Set effort for an existing role without changing its route or tool choices"""
    presets = menu.services.presets = Mock()
    preset = AgentPreset(name="scout", description="", model="test-model", tools=("read",), system=True, provider="test")
    presets.list.return_value = [preset]
    presets.load.return_value = preset
    await menu.route("menu:agents")
    await menu.click(row=0)
    await menu.click(row=0)
    await menu.click(row=1)
    await menu.click(row=3)
    presets.configure.assert_called_once_with(name="scout", model="test-model", effort="high", tools=("read",))


async def test_disabling_plugin_unloads_active_instructions(menu):
    """Disable a plugin, unload only its instructions and reconnect integrations"""
    manager = menu.services.plugins = Mock()
    manager.list.return_value = [{"name": "review", "enabled": True, "description": "Review changes", "version": "1.0", "source": "review"}]
    skills = menu.services.runtime.agent_run.context.skills = Mock()
    skills.state.active = {"review:check", "other:check"}
    menu.services.integrations = Mock()
    await menu.route("menu:plugins")
    await menu.click(row=2)
    await menu.click(row=1)
    manager.set_enabled.assert_called_once_with(name="review", enabled=False)
    skills.deactivate.assert_called_once_with(name="review:check")
    menu.services.integrations.reconnect_mcp.assert_called_once_with()
