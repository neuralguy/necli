from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from necli.infrastructure.configuration import ui as config_ui
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.working_view import WorkingRound
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings
from necli.interfaces.cli.ui.configuration.themes import t
from tests.ui.test_themes import MemorySettings


def test_working_frames_read_cached_appearance_without_disk_access(tmp_path, monkeypatch):
    """Render repeated live frames without filesystem metadata checks or reads"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    output = StringIO()
    console = Console(file=output, width=100)

    with use_ui_settings(settings=settings):
        projection = CliAgentProjection()
        projection.context = SimpleNamespace(interrupt_level=0, hard_interrupted=False)
        working = WorkingRound(projection=projection, model="test-model", index=0)
        console.print(working.render())
        revision = settings.appearance_revision()
        stat = Mock(side_effect=AssertionError("Rendering must not stat appearance files"))
        read = Mock(side_effect=AssertionError("Rendering must not read appearance files"))
        monkeypatch.setattr(target=Path, name="stat", value=stat)
        monkeypatch.setattr(target=Path, name="read_text", value=read)

        for _ in range(30):
            console.print(working.render())
            assert settings.appearance_revision() == revision
            assert settings.get(key="extend") == "builtin:themes/necli.toml"

        stat.assert_not_called()
        read.assert_not_called()

    assert "test-model" in output.getvalue()


def test_scalar_appearance_lookups_do_not_copy_values(tmp_path, monkeypatch):
    """Read immutable colors, symbols and spacing without defensive copies"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    accent = settings.get(key="colors.accent")
    separator = settings.get(key="symbols.separator")
    spacing = settings.get(key="spacing.plan_indent")
    copy = Mock(wraps=config_ui.deepcopy)
    monkeypatch.setattr(target=config_ui, name="deepcopy", value=copy)
    assert t(role="accent", settings=settings) == accent
    assert settings.get(key="symbols.separator") == separator
    assert settings.get(key="spacing.plan_indent") == spacing
    copy.assert_not_called()


def test_cached_containers_remain_isolated_from_callers(tmp_path):
    """Keep caller mutations out of the shared validated appearance"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    expected = settings.get(key="ui.resolved")
    colors = settings.get(key="colors")
    colors["accent"] = "changed"
    frames = settings.get(key="spinner.frames")
    frames.clear()
    resolved = settings.get(key="ui.resolved")
    resolved["colors"].clear()
    defaults = settings.get(key="ui.defaults")
    defaults["colors"].clear()
    assert settings.get(key="ui.resolved") == expected
    assert settings.get(key="ui.defaults")["colors"]


def test_unchanged_submission_keeps_revision_and_parsed_documents(tmp_path, monkeypatch):
    """Check timestamps once per submission without rebuilding unchanged appearance"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    revision = settings.appearance_revision()
    read = Mock(side_effect=AssertionError("Unchanged documents must not be read again"))
    expected_files = {
        tmp_path / "ui.toml",
        config_ui.resource_path("_bundle", "ui", "base.toml"),
        config_ui.resource_path("_bundle", "ui", "themes", "necli.toml"),
    }
    stat = Mock(wraps=Path.stat)
    monkeypatch.setattr(target=Path, name="read_text", value=read)
    monkeypatch.setattr(target=Path, name="stat", value=lambda file: stat(file))
    settings.refresh_appearance()
    checked_files = [call.args[0] for call in stat.call_args_list]
    assert set(checked_files) == expected_files
    assert len(checked_files) == len(set(checked_files))
    stat.reset_mock()
    assert settings.appearance_revision() == revision
    stat.assert_not_called()
    read.assert_not_called()


@pytest.mark.parametrize(argnames="changed_document", argvalues=["local", "parent", "base"])
def test_external_edits_apply_only_after_submission_refresh(tmp_path, monkeypatch, changed_document):
    """Refresh local overrides and every inherited document at the input boundary"""
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    source = config_ui.resource_path("_bundle", "ui", "base.toml")
    base = bundle / "base.toml"
    base.write_text(data=source.read_text(encoding="utf-8"), encoding="utf-8")
    parent = tmp_path / "parent.toml"
    parent.write_text(data='extend = "builtin:base.toml"\n', encoding="utf-8")
    local = tmp_path / "ui.toml"
    local.write_text(data='extend = "parent.toml"\n', encoding="utf-8")
    monkeypatch.setattr(target=config_ui, name="resource_path", value=lambda *parts: bundle)
    settings = UiSettingsAdapter(general=MemorySettings(), file=local)
    before = settings.get(key="colors.accent")
    revision = settings.appearance_revision()
    changed = {"local": local, "parent": parent, "base": base}[changed_document]
    document = config_ui.tomlkit.parse(string=changed.read_text(encoding="utf-8"))

    if "colors" not in document:
        document["colors"] = config_ui.tomlkit.table()

    document["colors"]["accent"] = "#123456"
    changed.write_text(data=config_ui.tomlkit.dumps(data=document), encoding="utf-8")
    assert settings.get(key="colors.accent") == before
    assert settings.appearance_revision() == revision
    settings.refresh_appearance()
    assert settings.get(key="colors.accent") == "#123456"
    assert settings.appearance_revision() > revision


def test_invalid_external_edit_is_reported_without_overwriting_file(tmp_path):
    """Propagate invalid TOML on refresh while preserving the edited document"""
    file = tmp_path / "ui.toml"
    settings = UiSettingsAdapter(general=MemorySettings(), file=file)
    revision = settings.appearance_revision()
    file.write_text(data="[broken", encoding="utf-8")
    assert settings.appearance_revision() == revision
    settings.refresh_appearance()

    with pytest.raises(expected_exception=config_ui.tomlkit.exceptions.ParseError):
        settings.get(key="colors.accent")

    assert file.read_text(encoding="utf-8") == "[broken"
    file.write_text(data='extend = "builtin:themes/necli.toml"\n', encoding="utf-8")
    assert settings.appearance_revision() > revision


def test_settings_writes_invalidate_only_the_owning_invocation(tmp_path):
    """Apply UI edits immediately without changing another invocation's snapshot"""
    file = tmp_path / "ui.toml"
    first = UiSettingsAdapter(general=MemorySettings(), file=file)
    second = UiSettingsAdapter(general=MemorySettings(), file=file)
    first_revision = first.appearance_revision()
    second_revision = second.appearance_revision()
    original = second.get(key="colors.accent")
    first.set_value(key="colors.accent", value="#123456")
    assert first.get(key="colors.accent") == "#123456"
    assert first.appearance_revision() > first_revision
    assert second.get(key="colors.accent") == original
    assert second.appearance_revision() == second_revision
    second.refresh_appearance()
    assert second.get(key="colors.accent") == "#123456"
    assert second.appearance_revision() > second_revision


def test_rejected_ui_edit_preserves_cached_appearance(tmp_path):
    """Keep the current validated snapshot when a settings write is rejected"""
    file = tmp_path / "ui.toml"
    settings = UiSettingsAdapter(general=MemorySettings(), file=file)
    expected = settings.get(key="ui.resolved")
    revision = settings.appearance_revision()
    saved = file.read_text(encoding="utf-8")

    with pytest.raises(expected_exception=ValueError):
        settings.set_value(key="animation.shimmer_radius", value=0.0)

    assert settings.get(key="ui.resolved") == expected
    assert settings.appearance_revision() == revision
    assert file.read_text(encoding="utf-8") == saved


def test_missing_parent_is_reported_at_refresh_and_recovers(tmp_path):
    """Report removed inherited files without breaking the active response snapshot"""
    parent = tmp_path / "parent.toml"
    document = 'extend = "builtin:themes/necli.toml"\n'
    parent.write_text(data=document, encoding="utf-8")
    file = tmp_path / "ui.toml"
    file.write_text(data='extend = "parent.toml"\n', encoding="utf-8")
    settings = UiSettingsAdapter(general=MemorySettings(), file=file)
    expected = settings.get(key="ui.resolved")
    parent.unlink()
    assert settings.get(key="ui.resolved") == expected

    with pytest.raises(expected_exception=FileNotFoundError):
        settings.refresh_appearance()

    parent.write_text(data=document, encoding="utf-8")
    settings.refresh_appearance()
    assert settings.get(key="ui.resolved") == expected
