from __future__ import annotations

import time

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import SettingsMenu, cell_width, strip_ansi
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig
from tests.integration.test_checkpoint94_terminal_menu_interrupts import _config, _key, _on_menu


@pytest.mark.parametrize("width", [32, 72, 120])
@pytest.mark.parametrize("language", ["ru", "en"])
def test_settings_frame_keeps_values_and_destructive_separator(tmp_path, width, language):
    """Keep framed settings within the terminal width in both locales"""
    settings = UiSettingsAdapter(general=Settings(language=language), file=tmp_path / "ui.toml")
    ui = UiDependencies(localization=Localization(settings=settings), settings=settings, display=None)
    menu = SettingsMenu(
        items=[
            {"label": "Proxy", "value": "socks5://localhost:1080"},
            {"label": "Reset", "role": "error", "divider_before": True},
        ],
        title="Settings",
        subtitle="Network settings",
        ui=ui,
    )
    with use_ui_settings(settings=settings):
        rendered = strip_ansi(s=menu.render(width=width))
    lines = rendered.splitlines()
    assert lines[0].startswith("╭")
    assert lines[-1].startswith("╰")
    assert "Reset" in rendered
    assert "─" * (cell_width(s=lines[0]) - 4) in lines[-3]
    assert all(cell_width(s=line) <= width for line in lines)
    assert menu.hint()


def test_proxy_panel_save_cancel_and_clear_in_terminal(tmp_path):
    """Persist proxy edits and return from cancelled input before clearing"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    try:
        rig.start(timeout=60)
        rig.send(text="/proxy")
        _on_menu(rig=rig, marker="Proxy for API requests")
        assert "╭".encode() in rig.output
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker="Proxy URL")
        _key(rig=rig, text="socks5://localhost:1080\r")
        rig.until(predicate=lambda: _config(rig=rig).get("proxy") == "socks5://localhost:1080")
        time.sleep(0.3)
        _key(rig=rig, text="\r")
        time.sleep(0.3)
        _key(rig=rig, text="https://unsaved.invalid\x1b")
        time.sleep(0.5)
        assert _config(rig=rig).get("proxy") == "socks5://localhost:1080"
        _key(rig=rig, text="\x1b[B\r")
        rig.until(predicate=lambda: _config(rig=rig).get("proxy") == "")
        _key(rig=rig, text="\x1b")
    finally:
        rig.close()


def test_params_panel_edit_cancel_toggle_and_effort_in_terminal(tmp_path):
    """Exercise parameter input, cancelled input, toggles, and nested selection"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UNUSED", []))

    try:
        rig.start(timeout=60)
        rig.send(text="/params")
        _on_menu(rig=rig, marker="Generation parameters")
        _key(rig=rig, text="\r")
        _on_menu(rig=rig, marker="New temperature")
        _key(rig=rig, text="1.25\r")
        rig.until(predicate=lambda: _config(rig=rig).get("temperature") == 1.25)
        time.sleep(0.3)
        _key(rig=rig, text="\r")
        time.sleep(0.3)
        _key(rig=rig, text="0.25\x1b")
        time.sleep(0.5)
        assert _config(rig=rig).get("temperature") == 1.25
        _key(rig=rig, text="\x1b[B" * 4 + "\r")
        rig.until(predicate=lambda: _config(rig=rig).get("pro") is True)
        time.sleep(0.3)
        _key(rig=rig, text="\x1b[B" * 3 + "\r")
        time.sleep(0.3)
        _key(rig=rig, text="\x1b[B\r")
        rig.until(predicate=lambda: _config(rig=rig).get("reasoning_effort") == "low")
        _key(rig=rig, text="\x1b")
    finally:
        rig.close()
