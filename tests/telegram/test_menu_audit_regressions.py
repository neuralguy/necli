import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.menu_state import TelegramMenuState
from necli.interfaces.telegram.models_menu import show_models
from necli.interfaces.telegram.provider_models import _correct_model_values, _parse_model_values, show_provider_model_actions
from necli.interfaces.telegram.parameters import flow_param_input
from necli.interfaces.telegram.constants import PAGINATED_PAGE_SIZE


class Bridge:
    def __init__(self):
        self.edit_inline_message = AsyncMock()
        self.answer_callback = AsyncMock()


def loc():
    return SimpleNamespace(t=lambda *, key, **kwargs: key)


def buttons(bridge):
    markup = bridge.edit_inline_message.call_args.kwargs['reply_markup']
    return [button.callback_data for row in markup.inline_keyboard for button in row]


async def dispatch(data, state, services, bridge):
    await route_callback(data=data, cb=object(), state=state, services=services, bridge=bridge, localization=loc(), subagent_views=None, poll=None, user_prompts=None)


def test_stale_model_callback_cannot_activate_or_add_route():
    async def run():
        model = SimpleNamespace(model_id='a', display_name='A')
        provider = SimpleNamespace(enabled=True, descriptor=SimpleNamespace(id='p'), models=[model])
        services = SimpleNamespace(settings=SimpleNamespace(get=lambda **kw: 'p'), providers=SimpleNamespace(list_providers=lambda: [provider]), runtime=SimpleNamespace(activate_model=AsyncMock()))
        state = TelegramMenuState(diagnostics=SimpleNamespace())
        bridge = Bridge()
        await show_models(object(), services=services, bridge=bridge, state=state, localization=loc())
        old = next(x for x in buttons(bridge) if x.startswith('mdlsel:'))
        assert len(old.encode()) <= 64
        state.route_pick_for = 'router'
        await show_models(object(), services=services, bridge=bridge, state=state, localization=loc())
        route = next(x for x in buttons(bridge) if x.startswith('mdlsel:'))
        await dispatch(old, state, services, bridge)
        state.route_pick_for = None
        await dispatch(route, state, services, bridge)
        assert bridge.answer_callback.await_count == 2
        services.runtime.activate_model.assert_not_awaited()
    asyncio.run(run())


def test_model_removal_cancel_and_confirm():
    async def run():
        model = SimpleNamespace(model_id='a', display_name='A', input_price=0, output_price=0, context_window=1000)
        provider = SimpleNamespace(models=[model], descriptor=SimpleNamespace(name='P'))
        providers = SimpleNamespace(get_provider=lambda **kw: provider, execute=lambda **kw: commands.append(kw['command']))
        services = SimpleNamespace(providers=providers, runtime=SimpleNamespace(refresh_active_model=AsyncMock()))
        commands = []
        state = TelegramMenuState(diagnostics=SimpleNamespace())
        bridge = Bridge()
        await dispatch('prmdelask:p:0', state, services, bridge)
        await dispatch(buttons(bridge)[1], state, services, bridge)
        assert not commands
        await dispatch('prmdelask:p:0', state, services, bridge)
        await dispatch(buttons(bridge)[0], state, services, bridge)
        assert commands[0].action == 'model_remove'
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['router', 'model', 'credential'])
def test_confirmation_rejects_mutated_target(kind, monkeypatch):
    async def run():
        router = {'id': 'r', 'name': 'old', 'routes': [{'model_id': 'a'}]}
        model = SimpleNamespace(model_id='a', display_name='old')
        credential = {'key': 'secret', 'label': 'old'}
        provider = SimpleNamespace(models=[model])
        services = SimpleNamespace(runtime=object(), providers=SimpleNamespace(
            routers=lambda: [router], get_provider=lambda **kw: provider,
            credentials=lambda **kw: [credential],
        ))
        delete_router = AsyncMock()
        delete_model = AsyncMock()
        key_action = AsyncMock()
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.delete_router', delete_router)
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.delete_provider_model', delete_model)
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.key_action_flow', key_action)
        state = TelegramMenuState(diagnostics=SimpleNamespace())
        bridge = Bridge()
        data = {'router': 'rtrdel:r', 'model': 'prmdelask:p:0', 'credential': 'prka:p:0:delete'}[kind]
        await dispatch(data, state, services, bridge)
        confirm = buttons(bridge)[0]
        if kind == 'router':
            router['routes'][0]['model_id'] = 'b'
        elif kind == 'model':
            model.display_name = 'changed'
        else:
            credential['label'] = 'changed'
        await dispatch(confirm, state, services, bridge)
        delete_router.assert_not_awaited()
        delete_model.assert_not_awaited()
        key_action.assert_not_awaited()
        assert bridge.answer_callback.await_args.kwargs['text'] == 'tgm.stale_menu'

    asyncio.run(run())


def test_confirmation_expires_after_navigation(monkeypatch):
    async def run():
        model = SimpleNamespace(model_id='a')
        services = SimpleNamespace(runtime=object(), providers=SimpleNamespace(get_provider=lambda **kw: SimpleNamespace(models=[model])))
        show = AsyncMock()
        delete = AsyncMock()
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.show_settings', show)
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.delete_provider_model', delete)
        state = TelegramMenuState(diagnostics=SimpleNamespace())
        bridge = Bridge()
        await dispatch('prmdelask:p:0', state, services, bridge)
        confirm = buttons(bridge)[0]
        await dispatch('menu:settings', state, services, bridge)
        await dispatch(confirm, state, services, bridge)
        delete.assert_not_awaited()
        assert bridge.answer_callback.await_args.kwargs['text'] == 'tgm.stale_menu'

    asyncio.run(run())


def test_route_picker_back_restores_routes_and_clears_mode(monkeypatch):
    async def run():
        show = AsyncMock()
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.show_routes', show)
        state = TelegramMenuState(diagnostics=SimpleNamespace(), route_pick_for='router-1')
        await dispatch('mdlback', state, SimpleNamespace(runtime=object()), Bridge())
        assert state.route_pick_for is None
        assert show.await_args.kwargs['router_id'] == 'router-1'
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['router', 'credential'])
def test_router_and_credential_removal_confirm_and_cancel(kind, monkeypatch):
    async def run():
        delete = AsyncMock()
        detail = AsyncMock()
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.delete_router', delete)
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.show_router_detail', detail)
        key_action = AsyncMock()
        monkeypatch.setattr('necli.interfaces.telegram.callbacks.key_action_flow', key_action)
        services = SimpleNamespace(runtime=object(), providers=SimpleNamespace(credentials=lambda **kw: [{'key': 'secret'}], routers=lambda: [{'id': 'r', 'name': 'R'}]))
        state = TelegramMenuState(diagnostics=SimpleNamespace())
        bridge = Bridge()
        data = 'rtrdel:r' if kind == 'router' else 'prka:p:0:delete'
        await dispatch(data, state, services, bridge)
        await dispatch(buttons(bridge)[1], state, services, bridge)
        delete.assert_not_awaited()
        if kind == 'credential':
            assert key_action.await_args.kwargs['action'] == 'menu'
        await dispatch(data, state, services, bridge)
        await dispatch(buttons(bridge)[0], state, services, bridge)
        if kind == 'router':
            delete.assert_awaited_once()
        else:
            assert key_action.await_args.kwargs['action'] == 'delete'
    asyncio.run(run())


def test_model_actions_back_keeps_page():
    async def run():
        model = SimpleNamespace(model_id='a', display_name='A', input_price=0, output_price=0, context_window=1000)
        services = SimpleNamespace(providers=SimpleNamespace(get_provider=lambda **kw: SimpleNamespace(models=[model] * (PAGINATED_PAGE_SIZE + 1))))
        bridge = Bridge()
        await show_provider_model_actions(object(), 'p', PAGINATED_PAGE_SIZE, services=services, bridge=bridge, state=TelegramMenuState(diagnostics=SimpleNamespace()), localization=loc())
        assert 'prms:p:1' in buttons(bridge)
    asyncio.run(run())


@pytest.mark.parametrize('value', ['nan', 'inf', '-inf'])
def test_prices_must_be_finite(value):
    with pytest.raises(ValueError):
        _parse_model_values('100', value, '0', default_context=1, default_input_price=0, default_output_price=0)


@pytest.mark.parametrize('value', ['nan', 'inf', '-inf'])
def test_temperature_rejects_nonfinite_and_reprompts(value, monkeypatch):
    async def run():
        ask = AsyncMock(side_effect=[value, '1'])
        monkeypatch.setattr('necli.interfaces.telegram.parameters.ask_value', ask)
        monkeypatch.setattr('necli.interfaces.telegram.parameters.show_params', AsyncMock())
        values = []
        services = SimpleNamespace(settings=SimpleNamespace(set_value=lambda **kw: values.append(kw)), runtime=SimpleNamespace(refresh_active_model=AsyncMock()))
        await flow_param_input(object(), 'temperature', services=services, bridge=Bridge(), state=object(), localization=loc())
        assert ask.await_count == 2
        assert values == [{'key': 'temperature', 'value': 1.0}]

    asyncio.run(run())


def test_numeric_correction_retains_other_fields(monkeypatch):
    async def run():
        monkeypatch.setattr('necli.interfaces.telegram.provider_models.ask_value', AsyncMock(return_value='2.5'))
        result = await _correct_model_values(answers=['id', 'name', '100', 'nan', '3'], start=2, defaults=(10, 0, 0), bridge=Bridge(), state=object(), localization=loc())
        assert result == ['id', 'name', '100', '2.5', '3']
    asyncio.run(run())


def test_temperature_reprompts_on_invalid_input(monkeypatch):
    async def run():
        ask = AsyncMock(side_effect=['wrong', '1.5'])
        monkeypatch.setattr('necli.interfaces.telegram.parameters.ask_value', ask)
        monkeypatch.setattr('necli.interfaces.telegram.parameters.show_params', AsyncMock())
        settings = SimpleNamespace(set_value=lambda **kw: values.append(kw))
        values = []
        services = SimpleNamespace(settings=settings, runtime=SimpleNamespace(refresh_active_model=AsyncMock()))
        await flow_param_input(object(), 'temperature', services=services, bridge=Bridge(), state=object(), localization=loc())
        assert ask.await_count == 2
        assert values == [{'key': 'temperature', 'value': 1.5}]
    asyncio.run(run())
