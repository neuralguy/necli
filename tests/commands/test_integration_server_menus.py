import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from prompt_toolkit.buffer import Buffer

from necli.application.integrations.service import IntegrationService
from necli.infrastructure.configuration import lsp, mcp
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.commands.menus._style import CardMenu
from necli.interfaces.cli.commands.menus.lsp import lsp_interactive
from necli.interfaces.cli.commands.menus.mcp import mcp_interactive
from necli.interfaces.cli.ui import overlays
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization
from tests.commands.test_stage10_5_params_menu_di import Settings
from tests.integration.test_checkpoint93_terminal_e2e import TerminalRig


@pytest.fixture
def ui(tmp_path):
    """Provide isolated menu presentation dependencies"""
    settings = UiSettingsAdapter(general=Settings(), file=tmp_path / "ui.toml")
    localization = Localization(settings=settings)
    localization.set_lang(lang="en")
    return UiDependencies(settings=settings, localization=localization, display=None)


class MenuShell:
    """Drive real overlays with scripted keyboard events"""

    def __init__(self, *, steps):
        """Store keyboard scripts and captured menu frames"""
        self.steps = iter(steps)
        self.overlay_buffer = Buffer()
        self.menus = []

    def overlay_budget(self):
        """Provide sufficient terminal space for compact menus"""
        return 40

    def set_dynamic(self, *, key, renderable):
        """Render progress feedback during reconnection"""
        assert key == "menu-wait"
        renderable()

    def clear_dynamic(self, *, key):
        """Accept completion of reconnection feedback"""
        assert key == "menu-wait"

    async def run_overlay(self, overlay):
        """Execute one script through actual overlay keyboard handling"""
        overlay.shell = self
        overlay.future = asyncio.get_running_loop().create_future()
        self.overlay_buffer.text = ""
        self.menus.append(overlay)

        for key in next(self.steps):
            overlay.handle_key(key=key, event=None)

        assert overlay.future.done()
        return overlay.future.result()


@pytest.fixture
def integration_service(tmp_path, monkeypatch):
    """Use real JSON configuration persistence and an isolated integration runtime"""
    servers = [
        {"id": "Alpha", "command": "missing-alpha", "enabled": True},
        {"id": "Beta", "command": "missing-beta", "enabled": False},
        {"id": "Gamma", "command": "missing-gamma", "enabled": True},
    ]
    monkeypatch.setattr(target=lsp, name="LSP_FILE", value=tmp_path / "lsp_servers.json")
    monkeypatch.setattr(target=mcp, name="MCP_FILE", value=tmp_path / "mcp_servers.json")
    monkeypatch.setattr(target=mcp.FilesystemPluginManager, name="mcp_servers", value=lambda self: [])
    lsp._save(data={"servers": servers})
    mcp._save(data={"servers": servers})
    runtime = Mock()
    return IntegrationService(runtime=runtime, mcp_config=mcp, lsp_config=lsp), runtime


@pytest.mark.parametrize("kind", ["lsp", "mcp"])
async def test_enter_toggles_persistently_without_submenus(kind, integration_service, ui):
    """Toggle both ways while retaining independent deletion marks"""
    service, runtime = integration_service
    shell = MenuShell(steps=[("space", "enter"), ("enter",), ("escape",)])

    if kind == "lsp":
        await lsp_interactive(service=service, shell=shell, ui=ui)
        assert service.lsp_configs()[0]["enabled"]
        assert runtime.restart_lsp.call_args_list == [call(server_id="Alpha"), call(server_id="Alpha")]
    else:
        await mcp_interactive(service=service, shell=shell, ui=ui)
        assert service.mcp_configs()[0]["enabled"]
        runtime.disconnect_mcp.assert_called_once_with(server_id="Alpha")
        runtime.reconnect_mcp.assert_called_once_with(server_id="Alpha")

    assert shell.menus[-1].checked == {0}


async def test_mcp_add_action_after_server_rows(integration_service, ui, monkeypatch):
    """Add and connect a server through the first management action"""
    service, runtime = integration_service
    answers = iter(["Delta", "missing-delta", "--stdio", "TOKEN=test"])

    async def ask_text(*, label, shell, ui):
        """Supply field values to the existing server editor interface"""
        assert label
        assert shell is not None
        assert ui is not None
        return next(answers)

    monkeypatch.setattr(target=overlays, name="ask_text", value=ask_text)
    shell = MenuShell(steps=[("down", "down", "down", "enter"), ("escape",)])
    await mcp_interactive(service=service, shell=shell, ui=ui)
    cfg = service.mcp_config(server_id="Delta")
    assert cfg["command"] == "missing-delta"
    assert cfg["args"] == ["--stdio"]
    assert cfg["env"] == {"TOKEN": "test"}
    runtime.reconnect_mcp.assert_called_once_with(server_id=None)


async def test_auto_diagnostics_toggle_does_not_mark_management_action(integration_service, ui):
    """Toggle diagnostics without marking a management action"""
    service, _ = integration_service
    initial = service.auto_diagnostics()
    shell = MenuShell(steps=[("down", "down", "down", "space", "enter"), ("escape",)])
    await lsp_interactive(service=service, shell=shell, ui=ui)
    assert service.auto_diagnostics() is not initial
    assert not shell.menus[1].checked


@pytest.mark.parametrize("kind", ["lsp", "mcp"])
@pytest.mark.parametrize("confirmation", [("enter",), ("up", "enter")])
async def test_batch_deletion_confirmation_and_selection(kind, confirmation, integration_service, ui):
    """Delete only marked servers after explicit destructive confirmation"""
    service, runtime = integration_service
    if kind == "lsp":
        delete_steps = ("down", "down", "down")
    else:
        delete_steps = ("down", "down")

    shell = MenuShell(steps=[("space", "down", "down", "space", *delete_steps, "enter"), confirmation, ("escape",)])

    if kind == "lsp":
        await lsp_interactive(service=service, shell=shell, ui=ui)
        servers = service.lsp_configs()
    else:
        await mcp_interactive(service=service, shell=shell, ui=ui)
        servers = service.mcp_configs()

    if confirmation == ("enter",):
        assert [cfg["id"] for cfg in servers] == ["Alpha", "Beta", "Gamma"]
        assert shell.menus[-1].checked == {0, 2}
        assert not runtime.method_calls
    else:
        assert [cfg["id"] for cfg in servers] == ["Beta"]
        assert shell.menus[-1].checked == set()

        if kind == "lsp":
            assert runtime.stop_lsp.call_args_list == [call(server_id="Alpha"), call(server_id="Gamma")]
            runtime.restart_lsp.assert_called_once_with(server_id=None)
        else:
            assert runtime.disconnect_mcp.call_args_list == [call(server_id="Alpha"), call(server_id="Gamma")]


@pytest.mark.parametrize("kind", ["lsp", "mcp"])
async def test_delete_without_marks_and_empty_server_list(kind, integration_service, ui):
    """Keep actions non-checkable and skip confirmation without selected servers"""
    service, runtime = integration_service
    if kind == "lsp":
        delete_steps = ("down",) * 5
    else:
        delete_steps = ("down",) * 4

    shell = MenuShell(steps=[(*delete_steps, "space", "enter"), ("escape",)])

    if kind == "lsp":
        await lsp_interactive(service=service, shell=shell, ui=ui)
        lsp._save(data={"servers": []})
    else:
        await mcp_interactive(service=service, shell=shell, ui=ui)
        mcp._save(data={"servers": []})

    assert len(shell.menus) == 2
    assert not shell.menus[0].checked
    assert not runtime.method_calls
    empty_shell = MenuShell(steps=[("space", "escape")])

    if kind == "lsp":
        await lsp_interactive(service=service, shell=empty_shell, ui=ui)
    else:
        await mcp_interactive(service=service, shell=empty_shell, ui=ui)

    assert not empty_shell.menus[0].checked


def test_space_selects_filtered_servers_but_not_actions(ui):
    """Space toggles matching server selections but not management actions"""
    shell = SimpleNamespace(overlay_budget=lambda: 40, overlay_buffer=Buffer())
    items = [
        {"label": "Alpha", "checkable": True},
        {"label": "Beta", "checkable": True},
        {"label": "Add server", "checkable": False, "divider_before": True},
        {"label": "Delete selected", "checkable": False, "role": "error"},
    ]
    menu = CardMenu(items=items, shell=shell, ui=ui, title="Servers", framed=True, multi=True, checked={1})
    menu.shell = shell
    menu.selected = 2
    menu.handle_key(key="space", event=None)
    assert menu.checked == {1}
    shell.overlay_buffer.text = "Beta"
    menu.on_text_changed(text="Beta")
    menu.handle_key(key="space", event=None)
    assert not menu.checked
    assert shell.overlay_buffer.text == "Beta"
    menu.on_text_changed(text="missing")
    menu.handle_key(key="space", event=None)
    assert not menu.checked


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.parametrize("kind", ["lsp", "mcp"])
def test_real_terminal_toggle_select_delete_and_persist(tmp_path, kind):
    """Exercise actual terminal keys and JSON persistence for both integration menus"""
    rig = TerminalRig(tmp_path=tmp_path, responder=lambda _: ("READY", []))
    path = rig.home / f"{kind}_servers.json"
    path.write_text(data=json.dumps({"servers": [
        {"id": "Alpha", "command": "missing-test-server", "enabled": False},
        {"id": "Beta", "command": "missing-test-server", "enabled": False},
    ]}))

    try:
        rig.start(timeout=30)
        rig.send(text=f"/{kind}")
        rig.until(predicate=lambda: b"Alpha" in rig.output and b"Beta" in rig.output, timeout=15)
        start = len(rig.output)
        os.write(rig.master, b"\r")
        rig.until(predicate=lambda: json.loads(s=path.read_text())["servers"][0]["enabled"], timeout=15)

        if kind == "mcp":
            rig.until(predicate=lambda: b"MCP servers" in rig.output[start:], timeout=30)

        start = len(rig.output)
        if kind == "lsp":
            os.write(rig.master, b" \x1b[B\x1b[B\x1b[B\x1b[B\r")
        else:
            os.write(rig.master, b" \x1b[B\x1b[B\x1b[B\r")

        rig.until(predicate=lambda: b"Delete 1 selected server?" in rig.output[start:], timeout=15)
        os.write(rig.master, b"\x1b[A\r")
        rig.until(predicate=lambda: [cfg["id"] for cfg in json.loads(s=path.read_text())["servers"]] == ["Beta"], timeout=15)
        assert not rig.requests

    finally:
        rig.close()
