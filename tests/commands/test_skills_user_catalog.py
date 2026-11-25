import asyncio
from pathlib import Path

import pytest

from necli.core.models.skills import SkillInfo
from necli.interfaces.cli.commands.menus import skills as menu
from tests.commands.test_stage10_5_skills_menu_di import scope


@pytest.mark.parametrize(argnames="include_user", argvalues=[False, True])
def test_catalog_only_shows_user_skills(monkeypatch, include_user):
    """Hide bundled and plugin instructions without removing them from discovery"""
    ui, shell, service = scope()
    service.known = {
        "bundled": SkillInfo(name="bundled", description="Bundled", path=Path("/bundle/skills/default/bundled"), body="Body"),
        "plugin:skill": SkillInfo(name="plugin:skill", description="Plugin", path=Path("/plugins/demo/skills/skill"), body="Body"),
    }

    if include_user:
        service.known["custom"] = SkillInfo(name="custom", description="User", path=service.user_directory / "custom", body="Body")

    calls = []

    async def choose(**kwargs):
        """Capture the displayed items before closing the menu"""
        calls.append(kwargs)
        return None

    monkeypatch.setattr(target=menu, name="card_menu", value=choose)
    asyncio.run(main=menu.skills_interactive(service=service, ui=ui, shell=shell))
    labels = [item.get("label") for item in calls[0]["items"]]
    assert "bundled" not in labels
    assert "plugin:skill" not in labels
    assert ("custom" in labels) == include_user
    assert ui.localization.t(key="skills.create") in labels
    assert "bundled" in service.known
    assert "plugin:skill" in service.known
