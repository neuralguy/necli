import asyncio
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import BufferControl, Layout, Window
from prompt_toolkit.output import DummyOutput

from necli.infrastructure.configuration.settings import SettingsAdapter
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.infrastructure.persistence import settings_store
from necli.interfaces.cli.commands.menus import keybinds
from necli.interfaces.cli.commands.menus.settings import settings_interactive
from necli.interfaces.cli.ui import prompt as prompt_module
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.keybindings import KeybindError
from necli.interfaces.cli.ui.prompt import InputPrompt
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.cli.ui.submissions import SUBMIT_INTERRUPT, SUBMIT_USER
from necli.interfaces.shared.localization import Localization


@pytest.fixture
def terminal(tmp_path, monkeypatch):
    """Compose an isolated production shell with real persistent settings"""
    monkeypatch.setattr(target=settings_store, name="CONFIG_FILE", value=tmp_path / "config.json")
    monkeypatch.setattr(target=settings_store, name="_config_cache", value=None)
    monkeypatch.setattr(target=settings_store, name="_config_load_failed", value=False)
    general = SettingsAdapter(overrides={"language": "en"})
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    settings.set_value(key="mascot.enabled", value=False)
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=object())
    shell = Shell(
        working_dir=str(tmp_path), ui=ui, slash_commands=(), history_path=tmp_path / "history",
        log_debug=lambda *args, **kwargs: None, log_warning=lambda *args, **kwargs: None,
        atomic_write=lambda **kwargs: None,
    )

    with use_ui_settings(settings=settings):
        yield shell, general, ui


async def wait_for_state(*, predicate):
    """Wait for actual application or buffer state with a bounded deadline"""
    async def ready():
        """Yield to terminal processing until the requested state exists"""
        while not predicate():
            await asyncio.sleep(delay=0.001)

    await asyncio.wait_for(fut=ready(), timeout=3)


@pytest.mark.asyncio
async def test_live_remap_submit_paste_disable_overlay_and_reset(terminal, monkeypatch, tmp_path):
    """Drive actual terminal bytes through live input remapping and overlay isolation"""
    shell, _, ui = terminal
    InputPrompt(
        shell=shell, ui=ui, diagnostics=SimpleNamespace(record=lambda **kwargs: None),
        session_location=lambda **kwargs: tmp_path,
    )
    monkeypatch.setattr(
        target=prompt_module, name="_get_clipboard_text", value=lambda **kwargs: "clipboard payload",
    )

    with create_pipe_input() as pipe:
        app = Application(
            layout=Layout(container=Window(content=BufferControl(buffer=shell.input_buffer))),
            key_bindings=shell.kb, input=pipe, output=DummyOutput(), full_screen=True,
        )
        running = asyncio.create_task(coro=app.run_async())

        try:
            await wait_for_state(predicate=lambda: app.is_running)
            shell.kb.configure(overrides={"submit": "ctrl+j", "paste": "f2", "interrupt": "off"})
            pipe.send_text(data="hello\r")
            await wait_for_state(predicate=lambda: shell.input_buffer.text == "hello")
            pipe.send_text(data="\n")
            submitted = await asyncio.wait_for(fut=shell.submissions.get(), timeout=3)
            assert submitted == (SUBMIT_USER, "hello")
            pipe.send_text(data="\x1bOQ")
            await wait_for_state(predicate=lambda: shell.input_buffer.text == "clipboard payload")
            pipe.send_text(data="\x03z")
            await wait_for_state(predicate=lambda: shell.input_buffer.text == "clipboard payloadz")
            assert shell.submissions.empty()
            received = []
            shell.overlay = SimpleNamespace(handle_key=lambda **kwargs: received.append(kwargs["key"]) or True)
            pipe.send_text(data="\r")
            await wait_for_state(predicate=lambda: received == ["enter"])
            assert shell.input_buffer.text == "clipboard payloadz"
            shell.overlay = None

            with pytest.raises(expected_exception=KeybindError):
                shell.kb.configure(overrides={"submit": "tab"})

            pipe.send_text(data="\n")
            submitted = await asyncio.wait_for(fut=shell.submissions.get(), timeout=3)
            assert submitted == (SUBMIT_USER, "clipboard payloadz")
            shell.kb.configure(overrides={"submit": "tab", "mode": "enter"})
            pipe.send_text(data="\r")
            await wait_for_state(predicate=lambda: shell.mode == "planning")
            pipe.send_text(data="swapped\t")
            submitted = await asyncio.wait_for(fut=shell.submissions.get(), timeout=3)
            assert submitted == (SUBMIT_USER, "swapped")
            shell.kb.configure(overrides={})
            pipe.send_text(data="\x03")
            submitted = await asyncio.wait_for(fut=shell.submissions.get(), timeout=3)
            assert submitted == (SUBMIT_INTERRUPT, None)
        finally:
            app.exit()
            await running


@pytest.mark.asyncio
@pytest.mark.parametrize(argnames="language", argvalues=["en", "ru"])
async def test_editor_validates_persists_reloads_and_resets(terminal, monkeypatch, language):
    """Exercise real menus and text validation with disk persistence and reload"""
    shell, general, ui = terminal
    general._overrides["language"] = language
    calls = []

    async def run_overlay(overlay):
        """Interact with rendered production overlays without a display server"""
        overlay.shell = shell
        overlay.future = asyncio.get_running_loop().create_future()
        shell.overlay_buffer.text = ""
        calls.append(overlay)
        overlay.render(width=120)

        if len(calls) == 1:
            overlay.handle_key(key="enter", event=None)
        elif len(calls) == 2:
            shell.overlay_buffer.text = "tab"
            overlay.handle_key(key="enter", event=None)
            assert overlay.error == ui.localization.t(key="keybinds.error_conflict", action=ui.localization.t(key="keybinds.mode"))
            assert not overlay.future.done()
            shell.overlay_buffer.text = "ctrl+j"
            overlay.handle_key(key="enter", event=None)
        else:
            overlay.handle_key(key="escape", event=None)

        return overlay.future.result()

    monkeypatch.setattr(target=shell, name="run_overlay", value=run_overlay)
    await keybinds.keybinds_interactive(services=SimpleNamespace(settings=general), ui=ui, shell=shell)
    assert general.get(key="keybinds") == {"submit": "ctrl+j"}
    monkeypatch.setattr(target=settings_store, name="_config_cache", value=None)
    assert SettingsAdapter().get(key="keybinds") == {"submit": "ctrl+j"}
    assert len(calls) == 3
    reloaded = Shell(
        working_dir=str(settings_store.CONFIG_FILE.parent), ui=ui, slash_commands=(),
        history_path=settings_store.CONFIG_FILE.parent / "reloaded-history",
        log_debug=lambda *args, **kwargs: None, log_warning=lambda *args, **kwargs: None,
        atomic_write=lambda **kwargs: None,
    )
    assert reloaded.kb.get_bindings_for_keys(keys=("c-j",))[-1].handler.__name__ == "enter"
    choices = iter([len(keybinds.DEFAULT_KEYBINDS) + 1, 0, None])

    async def reset_overlay(overlay):
        """Confirm the reset through its real confirmation overlay"""
        overlay.shell = shell
        overlay.render(width=120)
        return next(choices)

    monkeypatch.setattr(target=shell, name="run_overlay", value=reset_overlay)
    await keybinds.keybinds_interactive(services=SimpleNamespace(settings=general), ui=ui, shell=shell)
    assert general.get(key="keybinds") == {}
    assert [
        binding.keys for binding in shell.kb.get_bindings_for_keys(keys=("c-j",))
        if binding.keys != (Keys.Any,)
    ] == []


@pytest.mark.asyncio
async def test_ui_opens_keyboard_editor(terminal, monkeypatch):
    """Route the grouped settings entry into the production keyboard editor"""
    shell, general, ui = terminal
    choices = iter([4, None, None])
    titles = []

    async def choose(overlay):
        """Record each real menu and select the keyboard entry"""
        titles.append(overlay.card_title)
        return next(choices)

    monkeypatch.setattr(target=shell, name="run_overlay", value=choose)
    await settings_interactive(
        action="ui", services=SimpleNamespace(settings=general), ui=ui, shell=shell,
        user_prompts=object(), notifications=object(), open_insights=object(),
    )
    assert titles == [
        ui.localization.t(key="ui.title"), ui.localization.t(key="keybinds.title"),
        ui.localization.t(key="ui.title"),
    ]
