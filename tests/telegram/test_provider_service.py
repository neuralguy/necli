from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.bootstrap.providers import create_provider_services
from necli.core.models.providers import ProviderCommand
from necli.infrastructure.providers.config import ApiConfiguration
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram import credentials, provider_models
from necli.interfaces.telegram import providers as provider_menu
from necli.interfaces.telegram.callbacks import route_callback
from necli.interfaces.telegram.input import text_listener
from necli.interfaces.telegram.menu_state import TelegramMenuState


class Settings:
    def __init__(self):
        self.values = {}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


@pytest.fixture
def frontend(tmp_path):
    """Use the actual composed provider registry isolated from user settings."""
    configuration = ApiConfiguration(file=tmp_path / "apis.json")
    bundle = create_provider_services(
        configuration=configuration,
        settings=Settings(),
        definitions_directory=tmp_path / "definitions",
    )
    return SimpleNamespace(
        providers=bundle.providers,
        settings=Settings(),
        runtime=SimpleNamespace(refresh_active_model=AsyncMock()),
    )


def dependencies(frontend):
    return dict(
        services=frontend,
        bridge=SimpleNamespace(answer_callback=AsyncMock()),
        state=TelegramMenuState(diagnostics=Mock()),
        localization=SimpleNamespace(t=lambda *, key, **values: key),
    )


class ProviderForm:
    """Drive the Telegram form as if its prompts were delivered by the bot"""

    def __init__(self, *, frontend):
        """Connect the callback and text handlers to local prompt delivery"""
        self.dependencies = dependencies(frontend=frontend)
        self.prompts = asyncio.Queue()
        self.dependencies["bridge"].send_immediate = self.send
        self.dependencies["bridge"].edit_inline_message = AsyncMock()

    async def send(self, *, text, reply_markup):
        """Capture the prompt and the callback data assigned to each button"""
        buttons = {
            button.text.split()[-1].lower(): button.callback_data
            for row in reply_markup.inline_keyboard
            for button in row
        }
        self.prompts.put_nowait((text, buttons))
        return 1

    async def prompt(self):
        """Wait for the next delivered prompt"""
        return await asyncio.wait_for(fut=self.prompts.get(), timeout=2)

    async def click(self, *, data):
        """Deliver the selected callback to the real menu router"""
        await route_callback(data=data, cb=object(), subagent_views=None, poll=None, user_prompts=None, **self.dependencies)

    async def type(self, *, text):
        """Deliver a text message and confirm it was not sent to the agent"""
        assert await text_listener(text=text, bridge=self.dependencies["bridge"], state=self.dependencies["state"], localization=self.dependencies["localization"])

    async def finish(self):
        """Wait for the provider form task to complete"""
        task, = self.dependencies["state"]._tasks
        await asyncio.wait_for(fut=task, timeout=2)


def add_sample(frontend):
    return frontend.providers.execute(
        command=ProviderCommand(
            provider_id="sample",
            action="template_create",
            values={"template_id": "anthropic"},
        )
    )


async def resolved(value):
    return value


def test_provider_list_includes_created_provider(frontend):
    add_sample(frontend)
    providers = provider_menu._providers_list(providers=frontend.providers)
    assert [provider.descriptor.id for provider in providers] == ["sample"]


def test_prompt_cache_toggle_updates_provider(frontend, monkeypatch):
    add_sample(frontend)
    assert frontend.providers.get_provider(provider_id="sample").prompt_cache is True
    monkeypatch.setattr(provider_menu, "show_provider_detail", AsyncMock())
    asyncio.run(
        provider_menu.toggle_prompt_cache(
            cb=object(), provider_id="sample", **dependencies(frontend)
        )
    )
    assert frontend.providers.get_provider(provider_id="sample").prompt_cache is False


def test_streaming_toggle_updates_provider_and_refreshes_model(frontend, monkeypatch):
    add_sample(frontend)
    assert frontend.providers.get_provider(provider_id="sample").streaming is True
    monkeypatch.setattr(provider_menu, "show_provider_detail", AsyncMock())
    asyncio.run(
        provider_menu.toggle_streaming(cb=object(), provider_id="sample", **dependencies(frontend))
    )
    assert frontend.providers.get_provider(provider_id="sample").streaming is False
    frontend.runtime.refresh_active_model.assert_awaited_once()


@pytest.mark.parametrize("language", ["en", "ru"])
async def test_provider_removal_confirmation_uses_the_localized_action_heading(frontend, monkeypatch, language):
    """Keep the translated action heading and the exact confirmation value"""
    add_sample(frontend=frontend)
    frontend.settings.set_value(key="language", value=language)
    localization = Localization(settings=frontend.settings)
    ask = AsyncMock(return_value="sample")
    monkeypatch.setattr(target=provider_menu, name="ask_value", value=ask)
    monkeypatch.setattr(target=provider_menu, name="show_providers", value=AsyncMock())
    kwargs = dependencies(frontend=frontend)
    kwargs["localization"] = localization

    await provider_menu.delete_provider_flow(cb=object(), provider_id="sample", **kwargs)

    assert ask.await_args.kwargs["hint_html"] == (
        f"<b>{localization.t(key='tgm.pr_delete')}</b>\n"
        f"{localization.t(key='tgm.pr_delete_hint')}:\n<code>sample</code>"
    )
    assert frontend.providers.get_provider(provider_id="sample") is None


@pytest.mark.parametrize(("choice", "family", "url", "base_url", "key"), [
    ("api.type_openai", "openai", "https://custom.invalid/v1", "https://custom.invalid/v1", "test-key"),
    ("api.type_openai", "openai", "https://custom.invalid/v1/chat/completions/", "https://custom.invalid/v1", "test-key"),
    ("api.type_anthropic", "anthropic", "https://custom.invalid", "https://custom.invalid", ""),
])
async def test_add_provider_saves_name_inline_format_url_and_optional_key(frontend, tmp_path, choice, family, url, base_url, key):
    """Drive the callback and text inputs and inspect the persisted provider"""
    add_sample(frontend=frontend)
    form = ProviderForm(frontend=frontend)
    await form.click(data="prdadd")

    assert (await form.prompt())[0].splitlines()[1] == "api.field_name:"
    await form.type(text="Sample")
    title, buttons = await form.prompt()
    assert title.splitlines()[1] == "api.select_type:"
    assert set(buttons) == {"api.type_openai", "api.type_anthropic", "tgm.back"}
    await form.type(text="anthropic")
    await form.click(data=buttons[choice])

    title, _ = await form.prompt()
    assert title.splitlines()[1] == f"tgm.pr_add_url_{family}"
    await form.click(data=buttons["tgm.back"])
    await form.type(text="not a URL")
    assert (await form.prompt())[0].splitlines()[1] == "tgm.pr_add_url_invalid"
    await form.type(text=url)
    title, buttons = await form.prompt()
    assert title.splitlines()[1] == "tgm.key_send_hint"

    if key:
        await form.type(text=key)
    else:
        await form.click(data=buttons["tgm.settings_skip"])

    await form.finish()
    _, buttons = await form.prompt()
    assert set(buttons.values()) == {"prdsel:sample", "prdsel:sample-2", "prdadd", "menu:settings"}
    form.dependencies["bridge"].edit_inline_message.assert_not_awaited()
    saved = json.loads((tmp_path / "apis.json").read_text(encoding="utf-8"))
    original, created = saved["providers"]
    assert original["id"] == "sample"
    assert original["base_url"] == "https://api.anthropic.com"
    assert created["id"] == "sample-2"
    assert created["name"] == "Sample"
    assert created["api_format"] == family
    assert created["base_url"] == base_url
    expected_keys = {}

    if key:
        expected_keys["sample-2"] = [key]

    assert saved.get("keys", {}) == expected_keys


async def test_add_provider_can_go_back_and_exit_without_saving(frontend, tmp_path):
    """Return to the previous field, then cancel from the first step"""
    form = ProviderForm(frontend=frontend)
    await form.click(data="prdadd")
    await form.prompt()
    await form.type(text="Local Model")
    _, buttons = await form.prompt()
    await form.click(data=buttons["tgm.back"])
    title, buttons = await form.prompt()
    assert title.splitlines()[1] == "api.field_name:"
    await form.click(data=buttons["tgm.back"])
    await form.finish()
    form.dependencies["bridge"].edit_inline_message.assert_awaited_once()
    assert frontend.providers.list_providers() == ()
    assert not (tmp_path / "apis.json").exists()


def test_adding_credentials_and_model_persists_provider_data(frontend, monkeypatch):
    add_sample(frontend)
    monkeypatch.setattr(
        credentials, "input_sequence", lambda **kwargs: resolved(("secret", "Main", ""))
    )
    monkeypatch.setattr(credentials, "show_keys", AsyncMock())
    asyncio.run(
        credentials.add_key_flow(cb=object(), provider_id="sample", **dependencies(frontend))
    )

    monkeypatch.setattr(
        provider_models,
        "input_sequence",
        lambda **kwargs: resolved(("sample-model", "Sample Model", "100000", "1.5", "2")),
    )
    monkeypatch.setattr(provider_models, "show_provider_models", AsyncMock())
    asyncio.run(
        provider_models.add_provider_model_flow(
            cb=object(), provider_id="sample", **dependencies(frontend)
        )
    )

    assert frontend.providers.credentials(provider_id="sample")[0]["key"] == "secret"
    model = frontend.providers.get_provider(provider_id="sample").models[0]
    assert model.model_id == "sample-model"
    assert model.context_window == 100000
    assert model.input_price == 1.5
    assert model.output_price == 2.0
