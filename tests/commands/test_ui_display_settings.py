import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.infrastructure.configuration.frontend import DisplaySettingsAdapter
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import display, settings
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def scope(tmp_path):
    """Compose isolated display preferences and production menu dependencies"""
    general = Settings()
    appearance = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    ui = UiDependencies(
        settings=appearance,
        localization=Localization(settings=appearance),
        display=DisplaySettingsAdapter(settings=appearance),
    )
    services = SimpleNamespace(
        settings=appearance,
        tools=SimpleNamespace(list_tools=lambda: [{"name": "read"}, {"name": "patch_file"}]),
    )
    return services, ui, general, tmp_path / "ui.toml"


@pytest.mark.parametrize("language", ["ru", "en"])
def test_parent_enter_toggles_values_without_submenus(scope, language):
    """Toggle both preferences twice through real overlays and retain the cursor"""
    services, ui, general, file = scope
    ui.localization.set_lang(lang=language)
    notifications = Mock()
    actions = iter([1, 1, 3, 3, None])
    expected_notifications = [True, False, True, True, True]
    expected_diffs = ["display.diff_inline"] * 3 + ["display.diff_side_by_side", "display.diff_inline"]
    cursors = [0, 1, 1, 3, 3]
    selections = []
    shell = SimpleNamespace(overlay_budget=lambda: 30, overlay_buffer=SimpleNamespace(text=""))

    async def run_overlay(overlay):
        """Drive Enter on parent rows and inspect rebuilt localized values"""
        index = len(selections)
        assert overlay.selected == cursors[index]
        notification_key = "notifications.off"

        if expected_notifications[index]:
            notification_key = "notifications.on"

        assert overlay.items[1]["badge"] == ui.localization.t(key=notification_key)
        assert overlay.items[3]["badge"] == ui.localization.t(key=expected_diffs[index])
        selections.append(overlay.selected)
        choice = next(actions)

        if choice is None:
            return None

        overlay.selected = choice
        overlay.future = asyncio.get_running_loop().create_future()
        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell.run_overlay = run_overlay

    with use_ui_settings(settings=ui.settings):
        asyncio.run(main=settings.settings_interactive(
            action="ui", services=services, ui=ui, shell=shell,
            user_prompts=Mock(), notifications=notifications,
            open_insights=Mock(),
        ))

    assert len(selections) == 5
    notifications.notify_test.assert_called_once_with()
    restored = UiSettingsAdapter(general=general, file=file)
    assert restored.get(key="notifications_enabled", default=True) is True
    assert restored.get(key="diff.mode") == "inline"


@pytest.mark.parametrize("compact", [True, False])
def test_block_menu_persists_selection_in_both_modes(scope, compact):
    """Save block toggles through Enter in both display modes"""
    services, ui, general, file = scope
    cursors = []
    shell = SimpleNamespace(overlay_budget=lambda: 30, overlay_buffer=SimpleNamespace(text=""))

    async def run_overlay(overlay):
        """Exercise the mode selector, block checklist, and return to its parent"""
        cursors.append(overlay.selected)

        if len(cursors) == 4:
            mode = 1
            badge = "2"

            if compact:
                mode = 0
                badge = "1"

            assert overlay.items[mode]["badge"] == badge
            return None

        overlay.future = asyncio.get_running_loop().create_future()

        if len(cursors) == 1:
            assert overlay.items[0]["badge"] == "0"
            assert overlay.items[1]["badge"] == ui.localization.t(key="display.all")
            overlay.selected = 1

            if compact:
                overlay.selected = 0
        else:
            assert not overlay.multi
            assert [item["label"] for item in overlay.items[:3]] == ["read", "patch_file", "reasoning"]

            if len(cursors) == 3:
                restored = DisplaySettingsAdapter(settings=UiSettingsAdapter(general=general, file=file))
                assert restored.is_block_full(block_name="read", compact=compact) is compact
                assert overlay.selected == 0
                overlay.selected = 3

        overlay.handle_key(key="enter", event=None)
        return await overlay.future

    shell.run_overlay = run_overlay

    with use_ui_settings(settings=ui.settings):
        asyncio.run(main=display.full_blocks_interactive(services=services, shell=shell, ui=ui))

    assert cursors == [0, 0, 0, int(not compact)]
    restored = DisplaySettingsAdapter(settings=UiSettingsAdapter(general=general, file=file))
    expected = {"patch_file", "reasoning"}

    if compact:
        expected = {"read"}

    assert restored.get_full_blocks(compact=compact) == expected


def test_block_picker_cancel_leaves_preferences_unchanged(scope):
    """Leave stored preferences unchanged when cancelling the checklist"""
    services, ui, _, _ = scope
    shell = SimpleNamespace(overlay_budget=lambda: 30, overlay_buffer=SimpleNamespace(text=""))

    async def run_overlay(overlay):
        """Cancel the checklist without confirming any selection"""
        return None

    shell.run_overlay = run_overlay
    asyncio.run(main=display._choose_mode(compact=True, services=services, shell=shell, ui=ui))
    assert ui.display.get_full_blocks(compact=True) == set()


@pytest.mark.integration
@pytest.mark.slow
def test_ui_diff_toggle_and_block_navigation_in_terminal(tmp_path):
    """Toggle a persisted diff value and navigate both block levels in a real PTY"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("UI_READY", []))

    try:
        rig.start(timeout=30)
        start = len(rig.output)
        rig.send(text="/ui")
        rig.until(predicate=lambda: b"Lines stacked" in rig.output[start:], timeout=15)
        os.write(rig.master, b"\x1b[B\x1b[B\x1b[B\r")
        appearance = rig.home / "ui.toml"
        rig.until(predicate=lambda: appearance.exists() and 'side_by_side' in appearance.read_text(encoding="utf-8"), timeout=15)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: 'inline' in appearance.read_text(encoding="utf-8"), timeout=15)
        start = len(rig.output)
        os.write(rig.master, b"\x1b[A\r")
        rig.until(predicate=lambda: b"Compact mode" in rig.output[start:], timeout=15)
        start = len(rig.output)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: b"Choose blocks shown fully" in rig.output[start:], timeout=15)
        start = len(rig.output)
        os.write(rig.master, b"reasoning")
        rig.until(predicate=lambda: b"reasoning" in rig.output[start:], timeout=15)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: '"reasoning"' in appearance.read_text(encoding="utf-8"), timeout=15)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: '"reasoning"' not in appearance.read_text(encoding="utf-8"), timeout=15)
        config = json.loads(s=(rig.home / "config.json").read_text(encoding="utf-8"))
        assert config["notifications_enabled"] is False

    finally:
        rig.close()
