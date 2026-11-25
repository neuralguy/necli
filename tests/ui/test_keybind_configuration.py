import pytest
from prompt_toolkit.keys import Keys

from necli.interfaces.cli.ui.keybindings import (
    DEFAULT_KEYBINDS,
    KeybindError,
    parse_keybind,
    resolve_keybinds,
)


@pytest.mark.parametrize(
    argnames=("value", "expected"),
    argvalues=[
        (" Ctrl+J ", (Keys.ControlJ,)),
        ("c-j", (Keys.ControlJ,)),
        ("alt+enter", (Keys.Escape, Keys.ControlM)),
        ("alt+x", (Keys.Escape, "x")),
        ("shift+tab", (Keys.BackTab,)),
        ("ctrl+shift+left", (Keys.ControlShiftLeft,)),
        ("f2", (Keys.F2,)),
        ("off", ()),
    ],
)
def test_shortcut_notation_resolves_terminal_keys(*, value, expected):
    """Normalize supported modifier notation to the terminal key protocol"""
    assert parse_keybind(value=value) == expected


@pytest.mark.parametrize(
    argnames="value", argvalues=["a", "ctrl+unknown", "escape", "<any>", "<bracketed-paste>"],
)
def test_typing_and_protocol_events_cannot_replace_actions(*, value):
    """Reject shortcuts that could capture ordinary typing or protocol messages"""
    with pytest.raises(expected_exception=KeybindError) as error:
        parse_keybind(value=value)

    assert error.value.reason == "invalid"


@pytest.mark.parametrize(
    argnames=("overrides", "reason", "action"),
    argvalues=[
        ({"submit": "ctrl+i"}, "conflict", "mode"),
        ({"newline": "ctrl+m"}, "conflict", "submit"),
        ({"submit": "off"}, "submit_required", ""),
        ({"submit": None}, "invalid", "submit"),
        ({"missing": "f2"}, "unknown", "missing"),
        ([], "invalid", ""),
    ],
)
def test_invalid_maps_are_rejected_as_a_whole(*, overrides, reason, action):
    """Identify aliases, unknown actions and disabled submission before applying"""
    with pytest.raises(expected_exception=KeybindError) as error:
        resolve_keybinds(overrides=overrides)

    assert error.value.reason == reason
    assert error.value.action == action


def test_defaults_disabled_actions_and_key_swaps_resolve():
    """Retain all defaults and permit an explicit conflict-free key swap"""
    assert len(resolve_keybinds(overrides={})) == len(DEFAULT_KEYBINDS)
    resolved = resolve_keybinds(overrides={"submit": "tab", "mode": "enter", "paste": "off"})
    assert resolved["submit"] == (Keys.ControlI,)
    assert resolved["mode"] == (Keys.ControlM,)
    assert resolved["paste"] == ()
