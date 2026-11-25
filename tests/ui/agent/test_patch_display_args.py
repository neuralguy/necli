from copy import deepcopy

import pytest

from necli.interfaces.cli.ui.agent.tool_read_model import prepare_display_args


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize("invalid_patch", ["bad", None, 1, True, ["find", "replace"]])
def test_patch_display_preserves_invalid_items_without_mutating_arguments(expanded, invalid_patch):
    """Keep rejected patch items intact while formatting valid text for display"""
    args = {
        "path": "example.txt",
        "patches": [invalid_patch, {"find": "  one\n  two\n  three\n  four\n  five", "replace": "  new"}],
    }
    original = deepcopy(x=args)
    expected_find = "one\n\n… 3 lines\n\nfive"

    if expanded:
        expected_find = "one\ntwo\nthree\nfour\nfive"

    display = prepare_display_args(args=args, expanded=expanded, head=1, tail=1)

    assert display == {
        "path": "example.txt",
        "patches": [invalid_patch, {"find": expected_find, "replace": "new"}],
    }
    assert args == original
