import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.output import DummyOutput

from necli.core.models.providers import ModelConfigurationView
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui import menu
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.overlays import cell_width, strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin
from necli.interfaces.shared.localization import Localization


class Settings:
    """Store general settings independently of presentation defaults"""

    def __init__(self):
        """Initialize isolated persisted values"""
        self.values = {"language": "en"}

    def get(self, *, key, default=None):
        """Read a setting or its supplied default"""
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        """Save a value for subsequent catalog invocations"""
        self.values[key] = value


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    """Build real presentation dependencies and provider-scoped models"""
    general = Settings()
    settings = UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")
    ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=SimpleNamespace())
    models = [
        ModelConfigurationView(provider_id=provider, model_id=identity, display_name=name, context_window=128000, input_price=1, output_price=2)
        for provider, identity, name in [("a", "same", "Alpha"), ("b", "same", "Beta"), ("", "refresh", "Refresh")]
    ]
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: 100)
    monkeypatch.setattr(menu, "overlay_rows", lambda *, reserve, shell: 16 - reserve)
    return ui, models, general


def test_pin_search_unpin_and_reopen(catalog, monkeypatch):
    """Keep provider-scoped pins persisted and preserve the highlighted model"""
    ui, models, general = catalog
    calls = []

    async def run_panel(*, overlay):
        """Exercise callback state transitions and render the reopened catalog"""
        calls.append(overlay)
        render = overlay.render_fn
        key = overlay.on_key
        assert overlay.expand_height
        assert overlay.restore_input_to_bottom

        if len(calls) == 1:
            assert key("c-p", 1) == (True, 0, 4)
            assert general.values["pinned_models"] == [["b", "same"]]
            text = strip_ansi(s=render(0))
            assert text.index("Pinned") < text.index("Beta") < text.index("Provider A") < text.index("Alpha")
            assert text.index("Alpha") < text.index("Provider B") < text.rindex("Beta")
            assert text.count("Beta") == 2
            assert text.count("★") == 2
            assert "★" in text
            assert "128K" in text
            assert "ctrl+p" in strip_ansi(s=overlay.hint_text)
            assert key("z", 0) == (True, 0, 0)
            assert ui.localization.t(key="common.no_data") in strip_ansi(s=render(0))
            assert key("escape", 0) == (True, 0, 4)
            assert key("c-p", 3) is None
            return 0

        assert "Beta" in strip_ansi(s=render(0))
        assert key("ctrl-p", 0) == (True, 1, 3)
        assert general.values["pinned_models"] == []
        assert key("escape", 1) == (False, 1, 3)
        return None

    shell = SimpleNamespace(run_overlay=run_panel)

    with use_ui_settings(settings=ui.settings):
        for expected in (1, None):
            result = asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider A", "Provider B", "Refresh"], action_indices=(2,), catalog=True, shell=shell, ui=ui))
            assert result == expected


@pytest.mark.parametrize("width", [24, 48, 88])
def test_catalog_frame_fits_terminal(catalog, monkeypatch, width):
    """Keep single-line model entries within full-height terminal boundaries"""
    ui, models, _ = catalog
    monkeypatch.setattr(menu, "render_width", lambda **kwargs: width)

    async def run_panel(*, overlay):
        """Inspect the actual rendered catalog"""
        text = strip_ansi(s=overlay.render(width=width))
        assert text.startswith("╭")
        assert text.splitlines()[-1].endswith("╯")
        frame_width = cell_width(s=text.splitlines()[0])
        assert frame_width <= width
        assert all(cell_width(s=line) == frame_width for line in text.splitlines())
        assert "Alpha" in text
        assert "Provider A -" not in text
        assert len(text.splitlines()) == 16
        assert text.splitlines()[2].strip("│ ") == ""
        assert "Provider A" in text.splitlines()[4]
        assert text.count("Provider A") == 1
        owner = SimpleNamespace(
            overlay=overlay, ui=ui, _ovl_cache=None,
            _width=lambda: width, overlay_budget=lambda: 16,
        )
        actual = strip_ansi(s=ShellLayoutMixin._overlay_ansi(owner))
        assert actual == text
        assert actual.splitlines()[-1].endswith("╯")
        return None

    with use_ui_settings(settings=ui.settings):
        asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider A", "Provider B", "Refresh"], catalog=True, shell=SimpleNamespace(run_overlay=run_panel), ui=ui))


@pytest.mark.parametrize(
    ("keys", "pinned"),
    [
        ("\x1b[B\x10\r", [["b", "same"]]),
        ("\x1b[B\x10\x1b[B\x1b[B\r", [["b", "same"]]),
        ("\x1b[B\x10\x1b[B\x1b[B\x10\r", []),
    ],
)
def test_terminal_keys_pin_move_and_select(catalog, keys, pinned):
    """Drive real input decoding and overlay navigation through a terminal application"""
    ui, models, general = catalog

    async def scenario():
        """Send terminal control sequences through the real overlay key handler"""
        with create_pipe_input() as pipe:
            async def run_panel(*, overlay):
                """Run the actual panel overlay inside a prompt toolkit application"""
                bindings = KeyBindings()

                @bindings.add("down")
                @bindings.add("c-p")
                @bindings.add("enter")
                def handle(event):
                    """Forward decoded terminal keys to the overlay"""
                    key = event.key_sequence[0].key

                    if key == "c-m":
                        key = "enter"

                    overlay.handle_key(key=key, event=event)

                    if key == "enter":
                        event.app.exit(result=overlay.selected)

                app = Application(layout=Layout(Window()), key_bindings=bindings, input=pipe, output=DummyOutput())
                pipe.send_text(data=keys)
                return await asyncio.wait_for(app.run_async(), timeout=5)

            return await menu.select_api_model_menu(api_models=models, group_labels=["A", "B", "Refresh"], action_indices=(2,), catalog=True, shell=SimpleNamespace(run_overlay=run_panel), ui=ui)

    with use_ui_settings(settings=ui.settings):
        assert asyncio.run(scenario()) == 1

    assert general.values["pinned_models"] == pinned


@pytest.mark.parametrize("selection", [0, 2])
def test_pinned_and_provider_entries_select_the_same_model(catalog, selection):
    """Resolve both visible copies to the original provider-scoped model"""
    ui, models, general = catalog
    general.values["pinned_models"] = [["b", "same"]]

    async def run_overlay(*, overlay):
        """Keep both copies visible when filtering by provider"""
        assert overlay.total == 4
        assert overlay.on_key(key="b", sel=0) == (True, 0, 2)
        text = strip_ansi(s=overlay.render_fn(sel=0))
        assert text.count("Beta") == 2
        assert "Pinned" in text
        assert "Provider B" in text
        assert "Alpha" not in text
        assert overlay.on_key(key="escape", sel=0) == (True, 0, 4)
        return selection

    with use_ui_settings(settings=ui.settings):
        result = asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider A", "Provider B", "Refresh"], action_indices=(2,), catalog=True, shell=SimpleNamespace(run_overlay=run_overlay), ui=ui))

    assert result == 1


@pytest.mark.parametrize("selection", [0, 2])
def test_unpin_either_copy_keeps_the_provider_entry(catalog, selection):
    """Remove only the pinned copy when either visible entry is unpinned"""
    ui, models, general = catalog
    general.values["pinned_models"] = [["b", "same"]]

    async def run_overlay(*, overlay):
        """Unpin the selected copy and inspect the remaining provider row"""
        assert overlay.on_key(key="ctrl-p", sel=selection) == (True, 1, 3)
        text = strip_ansi(s=overlay.render_fn(sel=1))
        assert "Pinned" not in text
        assert "★" not in text
        assert text.count("Beta") == 1
        assert "Provider B" in text
        assert general.values["pinned_models"] == []
        return 1

    with use_ui_settings(settings=ui.settings):
        result = asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider A", "Provider B", "Refresh"], action_indices=(2,), catalog=True, shell=SimpleNamespace(run_overlay=run_overlay), ui=ui))

    assert result == 1


def test_provider_heading_is_not_repeated(catalog):
    """Group models under one live provider label and scroll to the last model"""
    ui, models, _ = catalog
    models = [replace(models[0], model_id=f"model-{index}", display_name=f"Model {index}") for index in range(20)]

    async def run_overlay(*, overlay):
        """Inspect grouped rows, scrolling and refreshed usage headings"""
        text = strip_ansi(s=overlay.render(width=100))
        assert text.count("Provider 3.14$") == 1
        assert "Provider 3.14$ -" not in text
        overlay.handle_key(key="end", event=None)
        text = strip_ansi(s=overlay.render(width=100))
        assert "Model 19" in text
        assert len(text.splitlines()) == 16
        return None

    with use_ui_settings(settings=ui.settings):
        asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider 3.14$"] * len(models), catalog=True, shell=SimpleNamespace(run_overlay=run_overlay), ui=ui))


def test_catalog_right_markers_and_provider_selection(catalog):
    """Right-align active and pinned markers and distinguish identical model IDs"""
    ui, models, general = catalog
    general.values["pinned_models"] = [["b", "same"]]
    models[0] = replace(models[0], input_price=0.125, output_price=25, context_window=1000000)

    async def run_overlay(*, overlay):
        """Inspect the model rows and keep action and empty frames at full height"""
        assert overlay.selected == 0
        text = strip_ansi(s=overlay.render_fn(0))
        beta = next(line for line in text.splitlines() if "Beta" in line)
        alpha = next(line for line in text.splitlines() if "Alpha" in line)
        assert beta.rstrip(" │").endswith("✓ ★")
        header = next(line for line in text.splitlines() if "Input" in line)
        assert text.count("Input") == 1
        assert text.count("Output") == 1
        assert text.count("Context") == 1
        assert header.index("Input") == beta.index("1.000$")
        assert alpha.index("0.125$") - alpha.index("Alpha") == max(len(model.display_name) for model in models) + 5
        assert cell_width(s=text.splitlines()[0]) < 100
        assert header.index("Output") == beta.index("2.000$")
        assert header.index("Context") == beta.index("128K")
        assert "[Price" not in text
        assert text.splitlines()[2].strip("│ ") == ""
        assert "Pinned" in text.splitlines()[4]
        assert "same" not in text
        assert "✓" not in alpha
        assert text.count("Provider B") == 1
        assert text.count("Beta") == 2
        assert text.count("✓ ★") == 2
        rows = text.splitlines()
        refresh_row = next(index for index, line in enumerate(rows) if "Refresh" in line)
        assert rows[refresh_row - 1].strip("│ ") == ""
        assert beta.index("Beta") == alpha.index("Alpha")
        provider_row = next(line for line in rows if "Pinned" in line)
        assert beta.index("Beta") == provider_row.index("Pinned") + 2
        assert beta.index("1.000$") == alpha.index("0.125$")
        assert beta.index("2.000$") == alpha.index("25.00$")
        assert beta.index("128K") == alpha.index("1M")
        assert "1$/2$ " not in beta
        assert "0.125$/25$ " not in alpha
        assert "·" not in beta
        assert len(strip_ansi(s=overlay.render(width=100)).splitlines()) == 16
        overlay.on_key("z", 0)
        assert len(strip_ansi(s=overlay.render(width=100)).splitlines()) == 16
        return None

    with use_ui_settings(settings=ui.settings):
        asyncio.run(menu.select_api_model_menu(api_models=models, group_labels=["Provider A", "Provider B", "Refresh"], action_indices=(2,), current_id="same", current_provider_id="b", catalog=True, shell=SimpleNamespace(run_overlay=run_overlay), ui=ui))
