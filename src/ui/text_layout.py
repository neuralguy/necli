"""Measure terminal-cell text and soft-wrap prompt-toolkit input

Classes:
    StandaloneMarkProcessor - Adds a display-only base before a line-leading combining mark
        apply_transformation - Adds the base and maps source cursor positions to displayed positions
    WordWrapProcessor - Inserts display-only padding before words that would cross a row boundary
        apply_transformation - Builds display fragments and cursor-position mappings for one row

Functions:
    terminal_program - Returns the terminal profile used for measured glyph widths
    visible_width - Returns terminal-cell width for plain text
    clip_visible - Clips text to a terminal-cell width and appends a tail marker
    clip_left_visible - Clips text from the left without splitting grapheme clusters
    wrap_visible - Wraps plain text by terminal-cell width without splitting grapheme clusters
    _codepoint_widths - Maps each code point to its grapheme cluster width contribution
    _word_wrap_data - Caches word-wrap measurements shared by height and display processing
    _word_wrap_padding - Computes display-only padding before words that would cross a row boundary
    _word_wrapped_rows - Counts rows after applying word-boundary wrapping
    wrapped_cursor_position - Finds the nearest cursor position one visual row away
"""

from __future__ import annotations

import os
import unicodedata
from functools import lru_cache

from prompt_toolkit.layout.processors import (
    Processor,
    Transformation,
    TransformationInput,
)
from prompt_toolkit.layout.utils import explode_text_fragments
from wcwidth import iter_graphemes
from wcwidth import width as terminal_width


def terminal_program() -> bool | str:
    """Return the terminal profile used for measured glyph widths"""
    if os.environ.get("VTE_VERSION"):
        return "vte"

    return True


def visible_width(s: str) -> int:
    """Return terminal-cell width for plain text"""
    return terminal_width(
        s,
        control_codes="ignore",
        term_program=terminal_program(),
    )


def clip_visible(s: str, width: int, tail: str = "…") -> str:
    """Clip text to a terminal-cell width and append a tail marker"""

    if width <= 0:
        return ""

    if visible_width(s=s) <= width:
        return s

    tail_width = visible_width(s=tail)

    if tail_width > width:
        return ""

    limit = width - tail_width
    out: list[str] = []
    used = 0

    for grapheme in iter_graphemes(s):
        grapheme_width = visible_width(s=grapheme)

        if used + grapheme_width > limit:
            break

        out.append(grapheme)
        used += grapheme_width

    return "".join(out) + tail


def clip_left_visible(s: str, width: int, head: str = "…") -> str:
    """Clip text from the left without splitting grapheme clusters"""
    if width <= 0:
        return ""

    if visible_width(s=s) <= width:
        return s

    head_width = visible_width(s=head)

    if head_width > width:
        return ""

    graphemes = list(iter_graphemes(s))
    out: list[str] = []
    used = head_width

    for grapheme in reversed(graphemes):
        grapheme_width = visible_width(s=grapheme)

        if used + grapheme_width > width:
            break

        out.append(grapheme)
        used += grapheme_width

    return head + "".join(reversed(out))


def wrap_visible(text: str, width: int) -> list[str]:
    """Wrap plain text by terminal-cell width without splitting grapheme clusters"""
    width = max(1, width)
    lines: list[str] = []
    current: list[str] = []
    current_width = 0

    for grapheme in iter_graphemes(text):
        grapheme_width = visible_width(s=grapheme)

        if current and current_width + grapheme_width > width:
            lines.append("".join(current))
            current = []
            current_width = 0

        current.append(grapheme)
        current_width += grapheme_width

    lines.append("".join(current))
    return lines


def _codepoint_widths(chars: list[str]) -> list[int]:
    """Map each code point to its grapheme cluster width contribution"""
    widths = [0] * len(chars)
    position = 0

    for grapheme in iter_graphemes("".join(chars)):
        widths[position] = visible_width(s=grapheme)
        position += len(grapheme)

    return widths


@lru_cache(maxsize=128)
def _word_wrap_data(text: str, width: int) -> tuple[tuple[tuple[int, int], ...], tuple[int, ...]]:
    """Cache word-wrap padding and code-point widths for one input and width"""
    width = max(1, width)
    chars = list(text)
    padding: dict[int, int] = {}
    codepoint_widths = _codepoint_widths(chars=chars)
    col = 0

    for index, char in enumerate(chars):
        if char and not char.isspace() and (index == 0 or chars[index - 1].isspace()):
            end = index

            while end < len(chars) and not chars[end].isspace():
                end += 1

            word_width = visible_width(s="".join(chars[index:end]))

            if col and word_width <= width and col + word_width > width:
                if width > col:
                    padding[index] = width - col

                col = width

        char_width = codepoint_widths[index]

        if col + char_width > width:
            col = 0

        col += char_width

    return tuple(padding.items()), tuple(codepoint_widths)


def _word_wrap_padding(chars: list[str], width: int) -> dict[int, int]:
    """Compute display-only padding before words that would cross a row boundary"""
    padding, _codepoint_widths = _word_wrap_data(text="".join(chars), width=width)
    return dict(padding)


def wrapped_cursor_position(
    text: str,
    cursor_position: int,
    width: int,
    direction: int,
) -> int | None:
    """Find the nearest source cursor position one visual row away"""
    width = max(1, width)
    positions: list[tuple[int, int]] = []
    visual_row = 0
    visual_column = 0
    source_position = 0

    for line in text.split("\n"):
        chars = list(line)
        padding_items, codepoint_widths = _word_wrap_data(text=line, width=width)
        padding = dict(padding_items)

        for index, _char in enumerate(chars):
            visual_column += padding.get(index, 0)

            if visual_column >= width:
                visual_row += visual_column // width
                visual_column %= width

            char_width = codepoint_widths[index]

            if visual_column + char_width > width:
                visual_row += 1
                visual_column = 0

            positions.append((visual_row, visual_column))
            visual_column += char_width
            source_position += 1

        if visual_column >= width:
            visual_row += visual_column // width
            visual_column %= width

        positions.append((visual_row, visual_column))

        if source_position < len(text):
            source_position += 1
            visual_row += 1
            visual_column = 0

    current_row, current_column = positions[cursor_position]
    target_row = current_row + direction
    candidates = [
        (abs(column - current_column), position)
        for position, (row, column) in enumerate(positions)
        if row == target_row
    ]

    if not candidates:
        return None

    return min(candidates)[1]


def _word_wrapped_rows(text: str, width: int) -> int:
    """Count rows after applying word-boundary wrapping"""
    padding_items, codepoint_widths = _word_wrap_data(text=text, width=width)
    padding = dict(padding_items)
    chars = list(text)
    width = max(1, width)
    rows = 1
    col = 0

    for index, _char in enumerate(chars):
        col += padding.get(index, 0)
        char_width = codepoint_widths[index]

        if col + char_width > width:
            rows += 1
            col = 0

        col += char_width

    return rows


class StandaloneMarkProcessor(Processor):
    """Add a display-only base before a line-leading combining mark"""

    def apply_transformation(self, ti: TransformationInput) -> Transformation:
        """Add the base and map source cursor positions to displayed positions"""
        fragments = explode_text_fragments(ti.fragments)

        if not fragments or not unicodedata.category(fragments[0][1]).startswith("M"):
            return Transformation(fragments=ti.fragments)

        style = fragments[0][0]
        return Transformation(
            [(style, "◌"), *fragments],
            source_to_display=lambda position: position + 1,
            display_to_source=lambda position: max(0, position - 1),
        )


class WordWrapProcessor(Processor):
    """Insert display-only padding before words that would cross a row boundary"""

    def apply_transformation(self, ti: TransformationInput) -> Transformation:
        """Build display fragments and cursor-position mappings for one row"""
        fragments = explode_text_fragments(ti.fragments)
        chars = [fragment[1] for fragment in fragments]
        width = max(1, ti.width)
        padding_items, codepoint_widths = _word_wrap_data(
            text="".join(chars), width=width
        )
        padding_by_index = dict(padding_items)
        result: list[tuple] = []
        # Source-to-display mapping size in character positions
        source_to_display = [0] * (len(chars) + 1)
        display_to_source: list[int] = []
        col = 0

        for index, fragment in enumerate(fragments):
            source_to_display[index] = len(result)

            padding = padding_by_index.get(index, 0)

            if padding:
                style = fragment[0]

                for _ in range(padding):
                    result.append((style, " "))
                    display_to_source.append(index)

                col = width

            char_width = codepoint_widths[index]

            if col + char_width > width:
                col = 0

            result.append(fragment)
            display_to_source.append(index)
            col += char_width

        source_to_display[len(chars)] = len(result)
        display_to_source.append(len(chars))

        return Transformation(
            result,
            source_to_display=lambda i: source_to_display[min(i, len(chars))],
            display_to_source=lambda i: display_to_source[
                min(i, len(display_to_source) - 1)
            ],
        )
