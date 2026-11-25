"""Regression checks for global UI performance improvements."""
from __future__ import annotations

from types import SimpleNamespace

from necli.infrastructure.configuration import ui as config_ui
from necli.infrastructure.configuration.ui import UiSettingsAdapter
from necli.interfaces.cli.ui.text_layout import (
    _codepoint_widths,
    _word_wrap_data,
    _word_wrapped_rows,
    wrapped_cursor_position,
)


def settings(tmp_path):
    general = SimpleNamespace(get=lambda *, key, default=None: default, set_value=lambda **kw: None)
    return UiSettingsAdapter(general=general, file=tmp_path / "ui.toml")


def test_ui_resources_root_resolved_once_but_external_theme_changes_reload(tmp_path, monkeypatch):
    original = config_ui.resource_path
    calls = []
    def path(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(config_ui, "resource_path", path)
    adapter = settings(tmp_path)
    first = adapter.get(key="colors.accent")
    assert first
    for _ in range(30):
        assert adapter.get(key="colors.accent") == first
    assert calls == [("_bundle", "ui")]
    adapter.set_value(key="colors.accent", value="#aabbcc")
    assert adapter.get(key="colors.accent") == "#aabbcc"
    assert calls == [("_bundle", "ui")]


def test_printable_ascii_fast_path_matches_unicode_and_wraps():
    assert _word_wrap_data("hello world", 8)[0] == ((6, 2),)
    inputs = ["short words", "foobar   1223", "a" * 2500, "hello\\world", "a b c " * 70]
    for value in inputs:
        assert _codepoint_widths(list(value)) == [1] * len(value)
        for width in (1, 2, 7, 32, 100):
            padding, widths = _word_wrap_data(value, width)
            assert len(widths) == len(value)
            assert all(0 < p <= width for _, p in padding)
            assert _word_wrapped_rows(value, width) >= 1
    for value in ("привет мир", "😊😊 ok", "e\u0301 test", "\tindent", ""):
        for width in (3, 12):
            assert _word_wrapped_rows(value, width) >= 1
            if value:
                assert wrapped_cursor_position(value, 0, width, 1) is None or isinstance(
                    wrapped_cursor_position(value, 0, width, 1), int
                )


def test_wrap_cache_bounded_under_long_typing():
    _word_wrap_data.cache_clear()
    _word_wrapped_rows.cache_clear()
    for i in range(80):
        text = "hello world " * 2000 + str(i)
        _word_wrapped_rows(text, 80)
    assert _word_wrap_data.cache_info().currsize <= 32
    assert _word_wrapped_rows.cache_info().currsize <= 8


def test_ascii_wrapped_height_matches_cell_by_cell_reference():
    from itertools import product

    alphabet = "a b"
    for size in range(8):
        for chars in product(alphabet, repeat=size):
            text = "".join(chars)
            for width in (1, 2, 3, 5, 8):
                padding_items, widths = _word_wrap_data(text, width)
                padding = dict(padding_items)
                expected = 1
                column = 0
                for index, char_width in enumerate(widths):
                    column += padding.get(index, 0)
                    if column + char_width > width:
                        expected += 1
                        column = 0
                    column += char_width
                assert _word_wrapped_rows(text, width) == expected
