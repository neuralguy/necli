from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width, strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def presentation(tmp_path):
    """Provide isolated theme and translation dependencies"""
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    return UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)


@pytest.mark.parametrize("width", [24, 48, 100])
@pytest.mark.parametrize("language", ["en", "ru"])
def test_compact_menu_scrolls_and_filters_within_shell_budget(presentation, width, language):
    ui = presentation
    ui.localization.set_lang(lang=language)
    shell = SimpleNamespace(overlay_budget=lambda: 18, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 18)
    items = [{"label": f"Item {index:02}", "hint": "Description", "badge": "On"} for index in range(30)]

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=items, shell=shell, ui=ui, title="Settings", framed=True)
        overlay.shell = shell
        owner.overlay = overlay
        initial = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        lines = initial.splitlines()
        assert len(lines) <= 18
        assert all(cell_width(s=line) == cell_width(s=lines[0]) for line in lines)
        assert cell_width(s=lines[0]) <= width
        assert "Item 00" in initial
        assert "Description" not in initial
        assert not overlay.restore_input_to_bottom

        for _ in range(29):
            overlay.handle_key(key="down", event=None)

        assert "Item 29" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        overlay.on_text_changed(text="Description")
        assert len(overlay.items) == 30
        overlay.on_text_changed(text="Item 17")
        assert overlay._original_index() == 17
        assert "Item 17" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        overlay.on_text_changed(text="missing")
        assert ui.localization.t(key="common.no_data") in strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))


@pytest.mark.parametrize("width", [24, 48, 100, 160])
def test_names_and_values_wrap_without_losing_text(presentation, width):
    """Keep long names and values through the actual shell frame"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 40, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    name = "Appearance 界面 " + "x" * 50
    value = "Persistent settings 界面 " + "y" * 50
    owner = SimpleNamespace(ui=ui, _ovl_cache=None, _width=lambda: width, overlay_budget=lambda: 40)

    with use_ui_settings(settings=ui.settings):
        overlay = CardMenu(items=[{"label": name, "badge": value, "hint": "Hidden explanation"}], shell=shell, ui=ui, title="Settings", framed=True)
        overlay.shell = shell
        owner.overlay = overlay
        lines = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner)).splitlines()
        marker = ui.settings.get(key="symbols.prompt")
        content = "".join(line.strip("│ ").removeprefix(marker).lstrip() for line in lines[1:-1])
        assert "".join(name.split()) in "".join(content.split())
        assert "".join(value.split()) in "".join(content.split())
        assert "Hidden explanation" not in content
        assert all(cell_width(s=line) <= width for line in lines)


def test_compact_multiselect_keeps_selection_after_filtering(presentation):
    """Show and update checked models using their original indices"""
    ui = presentation
    shell = SimpleNamespace(overlay_budget=lambda: 20, overlay_buffer=SimpleNamespace(text="", cursor_position=0))
    overlay = CardMenu(items=[{"label": "First"}, {"label": "Second"}], shell=shell, ui=ui, title="Models", framed=True, multi=True, split_focus=True, checked={0})

    with use_ui_settings(settings=ui.settings):
        overlay.on_text_changed(text="Second")
        overlay.handle_key(key="space", event=None)
        assert overlay.checked == {0, 1}
        assert overlay._original_index() == 1


@pytest.mark.integration
@pytest.mark.slow
def test_command_menus_cancel_and_return_to_terminal_input(tmp_path):
    """Cancel interactive menus, including insights, and complete a turn"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("COMPACT_MENUS_READY", [("finish", {"text": "COMPACT_MENUS_READY"})]))

    try:
        rig.start(timeout=30)

        menus = (
            ("/tg", "Telegram bot pool", "Пул Telegram-ботов"),
            ("/insights", "Interaction Insights", "Аналитика взаимодействия"),
            ("/prompts", "Model prompts", "Промпты модели"),
            ("/helpers", "Helper models", "Модели-хелперы"),
            ("/lsp", "LSP servers", "LSP-серверы"),
            ("/mcp", "MCP servers", "MCP-серверы"),
            ("/lang", "Pick interface language", "Выберите язык интерфейса"),
            ("/ui", "Interface settings", "Настройки интерфейса"),
            ("/agents", "Agent presets", "Пресеты агентов"),
            ("/plugin", "Plugins", "Плагины"),
            ("/skills", "Skills", "Навыки"),
            ("/autoprune", "Autoprune", "Autoprune"),
        )

        for command, english, russian in menus:
            start = len(rig.output)
            rig.send(text=command)

            def current_menu_visible(english=english, russian=russian, start=start):
                """Check whether the current menu title is visible"""
                text = strip_ansi(s=rig.output[start:].decode(errors="replace"))
                return english in text or russian in text

            rig.until(predicate=current_menu_visible, timeout=15)
            rig.return_to_input()

        rig.send(text="Confirm input still works")
        rig.until(predicate=lambda: b"COMPACT_MENUS_READY" in rig.output, timeout=20)
        rig.send(text="/terminal_rig_completed_probe")
        rig.until(predicate=lambda: b"Command /terminal_rig_completed_probe not found" in rig.output or "Команда /terminal_rig_completed_probe не найдена".encode() in rig.output, timeout=20)

    finally:
        rig.close()
