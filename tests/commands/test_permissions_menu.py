from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from necli.interfaces.cli.commands.menus import permissions as menu


@pytest.mark.parametrize("choices", [(None,), (3, 1, None), (0, None)])
async def test_permissions_menu_excludes_conversation_controls(monkeypatch, choices):
    """Keep conversation controls out of rows, counts and bulk grants"""
    settings = SimpleNamespace(
        get_decision=Mock(return_value="ask"),
        get_scope=Mock(return_value=None),
        set_decision=Mock(),
    )
    services = SimpleNamespace(tools=SimpleNamespace(list_tools=Mock(return_value=[
        {"name": "finish"},
        {"name": "read"},
        {"name": "compress_history"},
        {"name": "poll"},
        {"name": "shell"},
    ])))
    ui = SimpleNamespace(
        settings=SimpleNamespace(get=Mock(return_value="")),
        localization=SimpleNamespace(t=Mock(return_value="")),
    )
    picker = AsyncMock(side_effect=choices)
    detail = AsyncMock()
    monkeypatch.setattr(target=menu, name="card_menu", value=picker)
    monkeypatch.setattr(target=menu, name="facts_line", value=Mock(return_value=""))
    monkeypatch.setattr(target=menu, name="_tool_detail_menu", value=detail)
    shell = object()
    await menu.permissions_interactive(permissions=settings, services=services, shell=shell, ui=ui)
    assert [item["label"] for item in picker.call_args_list[0].kwargs["items"][:2]] == ["read", "shell"]
    assert len(picker.call_args_list[0].kwargs["items"]) == 5
    assert menu.facts_line.call_args_list[0].args == ("0 allow", "0 deny", "2 ask", "2 tools")
    assert {entry.kwargs["tool"] for entry in settings.get_decision.call_args_list} == {"read", "shell"}

    if choices[0] == 3:
        assert settings.set_decision.call_args_list == [
            call(tool="*", decision="allow", scope="process"),
            call(tool="read", decision="allow", scope="process"),
            call(tool="shell", decision="allow", scope="process"),
        ]
    else:
        settings.set_decision.assert_not_called()

    if choices[0] == 0:
        detail.assert_awaited_once_with(tool="read", permissions=settings, shell=shell, ui=ui)
    else:
        detail.assert_not_awaited()
