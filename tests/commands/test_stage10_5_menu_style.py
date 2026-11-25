from unittest.mock import Mock

from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.ui.dependencies import UiDependencies


def test_card_menu_renders_and_filters_with_explicit_dependencies():
    ui = Mock(spec=UiDependencies)
    ui.settings = Mock()
    ui.localization = Mock()
    ui.localization.t.return_value = "No data"
    menu = CardMenu(
        items=[
            {"label": "Alpha", "hint": "first"},
            {"label": "Beta", "hint": "second"},
        ],
        shell=Mock(),
        ui=ui,
        title="Choices",
    )

    rendered = menu.render(width=80)

    assert "Choices" in rendered
    assert "Alpha" in rendered
    assert menu.handle_key(key="down", event=None)
    assert menu.selected == 1
    menu.on_text_changed(text="alpha")
    assert [item["label"] for item in menu.items] == ["Alpha"]
    assert "Alpha" in menu.render(width=80)
