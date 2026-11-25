from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.ui import menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language: str = "ru") -> None:
        self.values = {"language": language}

    def get(self, *, key: str, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key: str, value) -> None:
        self.values[key] = value


def scope():
    settings = Settings()
    ui = UiDependencies(
        localization=Localization(settings=settings),
        settings=settings,
        display=SimpleNamespace(),
    )
    return ui, SimpleNamespace()


def model(name: str, model_id: str):
    return SimpleNamespace(
        display_name=name,
        model_id=model_id,
        input_price=0,
        output_price=0,
        context_window=8192,
    )


def test_pre_grouped_models_need_no_provider_implementation_callbacks(monkeypatch, bound_ui_settings):
    ui, shell = scope()
    captured = []

    async def run_panel(**kwargs):
        captured.append(kwargs)
        return kwargs["initial_selected"]

    monkeypatch.setattr(menu, "_run_panel", run_panel)
    models = [model("Model One", "one"), model("Model Two", "two")]
    choice = asyncio.run(
        menu.select_api_model_menu(
            api_models=models,
            current_id="two",
            group_labels=["Provider", "Provider"],
            shell=shell,
            ui=ui,
        )
    )
    assert choice == 1
    assert captured[0]["shell"] is shell
    assert captured[0]["ui"] is ui
    assert captured[0]["initial_selected"] == 1
    assert captured[0]["total"] == 2


def test_model_selector_cancellation_does_not_change_selection(monkeypatch, bound_ui_settings):
    ui, shell = scope()

    async def run_panel(**kwargs):
        return None

    monkeypatch.setattr(menu, "_run_panel", run_panel)
    choice = asyncio.run(
        menu.select_api_model_menu(
            api_models=[model("Model", "m")],
            group_labels=["Provider"],
            shell=shell,
            ui=ui,
        )
    )
    assert choice is None


def test_unlabelled_models_require_real_grouping_policies():
    ui, shell = scope()
    with pytest.raises(ValueError, match="grouping callbacks"):
        asyncio.run(
            menu.select_api_model_menu(
                api_models=[model("Model", "m")],
                shell=shell,
                ui=ui,
            )
        )


def test_mismatched_labels_are_rejected_instead_of_misrouting_selection():
    ui, shell = scope()
    with pytest.raises(ValueError, match="group_labels"):
        asyncio.run(
            menu.select_api_model_menu(
                api_models=[model("A", "a"), model("B", "b")],
                group_labels=["Provider"],
                shell=shell,
                ui=ui,
            )
        )

