from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from necli.interfaces.cli.commands.slash import _handle_slash
from necli.interfaces.cli.ui.overlays import TextOverlay


async def test_sandbox_slash_validates_and_persists_folder_settings(tmp_path):
    """Dispatch the real slash command and save only a confirmed, valid selection"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    extra = tmp_path / "additional files"
    extra.mkdir()
    saved = {}
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: saved.get(key, default)
    settings.set_value.side_effect = lambda *, key, value: saved.update({key: value})
    ui = SimpleNamespace(localization=SimpleNamespace(t=lambda *, key, **_: key))
    shell = SimpleNamespace(ui=ui, run_overlay=AsyncMock())
    services = SimpleNamespace(settings=settings, tools=object(), integrations=object(), diagnostics=Mock())

    async def invoke():
        """Open the menu through terminal slash dispatch"""
        return await _handle_slash(
            cmd="/sandbox", model="model", session=SimpleNamespace(working_dir=str(workspace)),
            skills=None, services=services, shell=shell,
        )

    async def pick_custom(overlay):
        """Validate paths relative to the session and use overlay confirmation semantics"""
        if not isinstance(overlay, TextOverlay):
            return 2

        assert overlay.validate("missing") == "sandbox.invalid_directories"
        value = "../additional files; .; ../additional files"
        assert overlay.validate(value) is None
        return value

    shell.run_overlay.side_effect = pick_custom
    await invoke()
    assert saved["sandbox"] == {"mode": "custom", "directories": [str(extra), str(workspace)]}

    shell.run_overlay.side_effect = [2, None]
    await invoke()
    assert settings.set_value.call_count == 1

    shell.run_overlay.side_effect = [1, 0]
    await invoke()
    assert saved["sandbox"] == {"mode": "workspace", "directories": [str(extra), str(workspace)]}
    await invoke()
    assert saved["sandbox"] == {"mode": "all", "directories": [str(extra), str(workspace)]}
