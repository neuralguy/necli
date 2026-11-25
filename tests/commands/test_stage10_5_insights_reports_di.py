import asyncio
from types import SimpleNamespace

import pytest

from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus import insights_reports as menu
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization


class Settings:
    def __init__(self, language: str):
        self.values = {"language": language}

    def get(self, *, key, default=None):
        return self.values.get(key, default)

    def set_value(self, *, key, value):
        self.values[key] = value


def deps(*, tmp_path, language="ru"):
    settings = UiSettingsAdapter(general=Settings(language), file=tmp_path / "ui.toml")
    return UiDependencies(
        localization=Localization(settings=settings), settings=settings, display=SimpleNamespace()
    ), object()


def test_listing_uses_injected_dependencies_without_creating_report(monkeypatch, tmp_path):
    ui, shell = deps(tmp_path=tmp_path)
    path = tmp_path / "report-2026.html"
    opened = []

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        opened.append(kwargs)
        return None

    monkeypatch.setattr(menu, "card_menu", choose)
    asyncio.run(
        menu.insights_reports_interactive(
            list_saved_reports=lambda: [path],
            delete_saved_report=lambda _: pytest.fail("deleted without confirmation"),
            shell=shell,
            ui=ui,
        )
    )
    assert len(opened) == 1
    assert not path.exists()


def test_delete_requires_confirmation_and_uses_injected_storage(monkeypatch, tmp_path):
    ui, shell = deps(tmp_path=tmp_path)
    path = tmp_path / "report-1.html"
    reports = [path]
    calls = iter([0, 1, None])
    confirmations = []

    async def choose(**kwargs):
        assert kwargs["shell"] is shell and kwargs["ui"] is ui
        return next(calls)

    async def confirm(**kwargs):
        confirmations.append(kwargs)
        return True

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "confirm_delete", confirm)
    asyncio.run(
        menu.insights_reports_interactive(
            list_saved_reports=lambda: list(reports),
            delete_saved_report=lambda report: reports.remove(report),
            ui=ui,
            shell=shell,
        )
    )
    assert reports == []
    assert confirmations[0]["shell"] is shell
    assert confirmations[0]["ui"] is ui


def test_edit_preserves_report_and_uses_injected_editor(monkeypatch, tmp_path):
    ui, shell = deps(tmp_path=tmp_path)
    path = tmp_path / "report-2.html"
    answers = iter([0, 0, None])
    edited = []

    async def choose(**kwargs):
        return next(answers)

    async def edit(*, path):
        edited.append(path)

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "open_in_editor", edit)
    asyncio.run(
        menu.insights_reports_interactive(
            list_saved_reports=lambda: [path],
            delete_saved_report=lambda _: pytest.fail("delete called"),
            ui=ui,
            shell=shell,
        )
    )
    assert edited == [str(path)]


def test_composition_uses_owned_directory_and_deletes_selected_report(monkeypatch, tmp_path):
    from necli.bootstrap.insights import bind_insights_reports_menu
    from necli.infrastructure.persistence.insights_report import write_report

    ui, shell = deps(tmp_path=tmp_path)
    directory = tmp_path / "owned" / "reports"
    other = tmp_path / "unrelated"
    other.mkdir()
    write_report(html_text="other", report_directory=other)
    saved = write_report(html_text="mine", report_directory=directory)
    choices = iter([0, 1, None])

    async def choose(**kwargs):
        """Choose a report action using the injected shell"""
        assert kwargs["shell"] is shell
        return next(choices)

    async def confirm(**kwargs):
        """Confirm deletion of the selected report"""
        return True

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "confirm_delete", confirm)
    launch = bind_insights_reports_menu(report_directory=directory, ui=ui, shell=shell)
    asyncio.run(launch())
    assert not saved.exists()
    assert len(list(other.glob("*.html"))) == 1


def test_composition_rejects_escaped_symlink(monkeypatch, tmp_path):
    from necli.bootstrap.insights import bind_insights_reports_menu

    directory = tmp_path / "reports"
    directory.mkdir()
    other = tmp_path / "other.html"
    other.write_text("do not delete")
    (directory / "report-evil.html").symlink_to(other)
    ui, shell = deps(tmp_path=tmp_path)
    choices = iter([0, 1])

    async def choose(**kwargs):
        """Choose an action for the escaped report"""
        return next(choices)

    async def confirm(**kwargs):
        """Confirm the attempted deletion"""
        return True

    monkeypatch.setattr(menu, "card_menu", choose)
    monkeypatch.setattr(menu, "confirm_delete", confirm)
    launch = bind_insights_reports_menu(report_directory=directory, ui=ui, shell=shell)
    with pytest.raises(ValueError, match="escapes"):
        asyncio.run(launch())
    assert other.read_text() == "do not delete"
