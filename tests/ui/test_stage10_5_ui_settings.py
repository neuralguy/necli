import json
from io import StringIO
from pathlib import Path

import pytest
import tomlkit
from rich.console import Console

from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.configuration.frontend import DisplaySettingsAdapter
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.agent import tool_view
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


class MemorySettings:
    """Store general settings through the neutral port contract"""

    def __init__(self) -> None:
        """Initialize isolated general settings state"""
        self.values: dict[str, object] = {}

    def get(self, *, key: str, default: object = None) -> object:
        """Return a stored general setting or the supplied default"""
        return self.values.get(key, default)

    def set_value(self, *, key: str, value: object) -> None:
        """Persist a general setting in isolated state"""
        self.values[key] = value


def test_ui_routes_own_namespaces_to_file(tmp_path: Path) -> None:
    """Check dotted UI options persist in the owned file without general settings"""
    settings = MemorySettings()
    file = tmp_path / "ui.toml"
    adapter = UiSettingsAdapter(general=settings, file=file)

    adapter.set_value(key="mascot.enabled", value=False)
    adapter.set_value(key="limits.max_width", value=120)

    document = tomlkit.parse(string=file.read_text(encoding="utf-8")).unwrap()
    assert document["mascot"] == {"enabled": False}
    assert document["limits"] == {"max_width": 120}
    assert adapter.get(key="mascot.enabled") is False
    assert adapter.get(key="limits.max_width") == 120
    assert adapter.get(key="mascot")["enabled"] is False
    assert settings.values == {}


@pytest.mark.parametrize("tool_name", ["create_file", "patch_file"])
@pytest.mark.parametrize("expanded", [True, False])
def test_display_preferences_persist_and_control_file_rendering(tmp_path: Path, monkeypatch, tool_name: str, expanded: bool) -> None:
    """Exercise persisted display selections through actual file-block rendering"""
    general = MemorySettings()
    file = tmp_path / "ui.toml"
    settings = UiSettingsAdapter(general=general, file=file)
    display = DisplaySettingsAdapter(settings=settings)
    blocks = set()

    if expanded:
        blocks.add(tool_name)

    display.set_full_blocks(compact=True, blocks=blocks)
    display.set_full_blocks(compact=False, blocks={"read"})
    settings.set_value(key="limits.compact_preview_lines", value=2)
    restored = UiSettingsAdapter(general=general, file=file)
    restored_display = DisplaySettingsAdapter(settings=restored)
    assert restored_display.get_full_blocks(compact=True) == blocks
    assert restored_display.get_full_blocks(compact=False) == {"read"}
    assert restored_display.is_block_full(block_name=tool_name, compact=True) is expanded
    assert general.values == {}
    lines = [f"marker_{index:02d}" for index in range(20)]
    call = ToolCall(command="", tool_name=tool_name, args={"path": "example.txt", "content": "\n".join(lines)})
    result = ToolResult(name=tool_name, status="ok", output="saved")

    if tool_name == "patch_file":
        result.patch_changes = [{"old_lines": [], "new_lines": lines}]

    rendered = []
    monkeypatch.setattr(target=tool_view, name="print_block", value=lambda *, renderable: rendered.append(renderable))

    with use_ui_settings(settings=restored):
        tool_view.show_tool_combined(call=call, result=result)

    output = StringIO()
    Console(file=output, width=100).print(rendered[0])
    assert "marker_00" in output.getvalue()
    assert ("marker_19" in output.getvalue()) is expanded
    assert ("ctrl+o" in output.getvalue().lower()) is not expanded
    assert ("+18 lines" in output.getvalue()) is not expanded


@pytest.mark.parametrize(
    ("status", "message", "patch_changes", "expected"),
    [
        ("ok", "No changes in example.txt", None, "No changes in example.txt"),
        ("ok", "saved", None, "saved"),
        (
            "ok",
            "✓ example.txt updated (1 changed)",
            [{"old_lines": ["old_marker"], "new_lines": ["new_marker"]}],
            "new_marker",
        ),
        ("error", "File not found: example.txt", None, "File not found: example.txt"),
    ],
)
def test_patch_result_always_displays_completed_output(
    tmp_path: Path, monkeypatch, status: str, message: str, patch_changes, expected: str
) -> None:
    """Render patch outcomes without leaving a completed block with only a title"""
    settings = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "ui.toml")
    call = ToolCall(command="", tool_name="patch_file", args={"path": "example.txt"})
    result = ToolResult(
        name="patch_file", status=status, output=message, patch_changes=patch_changes
    )
    output = StringIO()
    terminal = Console(file=output, width=100)
    monkeypatch.setattr(
        target=tool_view,
        name="print_block",
        value=lambda *, renderable: terminal.print(renderable),
    )

    with use_ui_settings(settings=settings):
        tool_view.show_tool_combined(call=call, result=result)

    assert expected in output.getvalue()


def test_general_keys_forward_to_settings_port(tmp_path: Path) -> None:
    """Check non-UI keys never touch the owned file"""
    settings = MemorySettings()
    file = tmp_path / "ui.json"
    adapter = UiSettingsAdapter(general=settings, file=file)

    adapter.set_value(key="language", value="ru")
    adapter.set_value(key="theme", value="nord")

    assert settings.values == {"language": "ru", "theme": "nord"}
    assert adapter.get(key="language") == "ru"
    assert adapter.get(key="theme") == "nord"
    assert not file.exists()


def test_get_applies_missing_values_from_caller(tmp_path: Path) -> None:
    """Check reads honor the caller default when the owned file is absent"""
    adapter = UiSettingsAdapter(general=MemorySettings(), file=tmp_path / "absent.json")

    assert adapter.get(key="mascot.enabled", default=True) is True
    assert adapter.get(key="symbols.tree_branch", default="├─ ") == "├─ "
    assert adapter.get(key="language", default="en") == "en"


def test_corrupt_ui_file_raises_and_preserves_content(tmp_path: Path) -> None:
    """Check unreadable UI files raise instead of reporting absent defaults"""
    file = tmp_path / "ui.json"
    file.write_text("{broken", encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file.with_suffix(".toml"))

    with pytest.raises(json.JSONDecodeError):
        adapter.get(key="mascot.enabled", default=True)

    with pytest.raises(json.JSONDecodeError):
        adapter.set_value(key="mascot.enabled", value=False)

    assert file.read_text(encoding="utf-8") == "{broken"


def test_non_object_ui_file_raises(tmp_path: Path) -> None:
    """Check non-object UI file roots raise an actionable error"""
    file = tmp_path / "ui.json"
    file.write_text("[]", encoding="utf-8")
    adapter = UiSettingsAdapter(general=MemorySettings(), file=file.with_suffix(".toml"))

    with pytest.raises(ValueError, match="JSON object"):
        adapter.get(key="mascot.enabled", default=True)

    with pytest.raises(ValueError, match="JSON object"):
        adapter.set_value(key="limits.max_width", value=120)

    assert file.read_text(encoding="utf-8") == "[]"


