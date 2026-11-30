from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from io import StringIO

from rich.console import Group
from rich.table import Table
from rich.text import Text

from necli.interfaces.cli.ui.agent.markdown import ThoughtMarkdown
from necli.interfaces.cli.ui.agent.projection_context import latex_converter_for_render
from necli.interfaces.cli.ui.agent.think_view import (
    append_expand_hint,
    collapsed_thought_text,
    compact_thought_preview,
)
from necli.interfaces.cli.ui.agent.tool_read_model import (
    format_path_for_title as _format_path_for_title,
)
from necli.interfaces.cli.ui.agent.tool_view import (
    is_expanded_preview,
    spinner_frames,
    tool_display,
    tool_title_arg,
)
from necli.interfaces.cli.ui.configuration.i18n import plural as _plural
from necli.interfaces.cli.ui.configuration.legacy_read import (
    is_block_full_for_render as is_block_full,
)
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.formatting import latex_to_unicode
from necli.interfaces.cli.ui.text_layout import clip_visible


def _json_argument_start(body: str, key: str) -> int:
    """Locate the first character of an argument value"""
    position = body.find(f'"{key}"')

    while position >= 0:
        position += len(key) + 2

        while position < len(body) and body[position].isspace():
            position += 1

        if position < len(body) and body[position] == ":":
            position += 1
            break

        position = body.find(f'"{key}"', position)

    if position < 0:
        return len(body)

    while position < len(body) and body[position].isspace():
        position += 1

    return position


def _partial_json_string(fragment: str) -> str:
    """Decode a string fragment up to any unfinished escape sequence"""
    partial = fragment[1:]

    if (len(partial) - len(partial.rstrip("\\"))) % 2:
        partial = partial[:-1]

    try:
        text = json.loads(s=f'"{partial}"')
    except json.JSONDecodeError as error:
        if error.msg != "Invalid \\uXXXX escape":
            return ""

        text = json.loads(s=f'"{partial[:error.pos - 2]}"')

    if text and 0xD800 <= ord(text[-1]) <= 0xDBFF:
        return text[:-1]

    return text


# Find a JSON string terminator, escape prefix or unescaped control character
_JSON_STRING_SPECIAL = re.compile(r'["\\\x00-\x1f]')


class _JsonString:
    """Decode a growing JSON string, retaining an incomplete escape at the cursor"""

    def __init__(self, start: int) -> None:
        """Start after the opening quote"""
        self.position = start + 1
        self.result = StringIO()
        self.complete = False
        self.invalid = False
        self._text = ""

    def read(self, body: str) -> tuple[str, int] | None:
        """Return decoded text and the closing position, or use the full decoder on malformed input"""
        if self.invalid:
            return None

        if self.complete:
            return self._text, self.position

        while not self.complete and self.position < len(body):
            special = _JSON_STRING_SPECIAL.search(body, self.position)
            end = len(body)

            if special is not None:
                end = special.start()

            if end > self.position:
                self.result.write(body[self.position:end])

            self.position = end

            if special is None:
                break

            character = body[self.position]

            if character == '"':
                self.position += 1
                self.complete = True
                break

            if character != "\\":
                self.invalid = True
                return None

            end = self.position + 2

            if end > len(body):
                break

            if body[self.position + 1] == "u":
                end += 4

            if end > len(body):
                break

            try:
                decoded = json.loads(s=f'"{body[self.position:end]}"')

                if 0xD800 <= ord(decoded) <= 0xDBFF:
                    if end == len(body):
                        break

                    if body[end] == "\\" and end + 1 == len(body):
                        break

                    if body.startswith("\\u", end) and end + 6 > len(body):
                        break

                    if body.startswith("\\u", end):
                        following = json.loads(s=f'"{body[self.position:end + 6]}"')

                        if len(following) == 1:
                            decoded = following
                            end += 6

            except json.JSONDecodeError:
                self.invalid = True
                return None

            self.result.write(decoded)
            self.position = end

        if self.complete:
            self._text = self.result.getvalue()
            self.result.close()
            return self._text, self.position

        return self.result.getvalue(), self.position


class ToolArgumentPreview:
    """Track decoded strings and argument locations for one active tool call"""

    def __init__(self) -> None:
        """Initialize the current source and its decoded argument state"""
        self.body = ""
        self._positions: dict[str, int] = {}
        self._strings: dict[int, _JsonString] = {}

    def update(self, body: str) -> None:
        """Keep decode state only as long as the source is append-only"""
        if not body.startswith(self.body):
            self._positions.clear()
            self._strings.clear()

        self.body = body

    def position(self, key: str) -> int:
        """Reuse the source location once the value begins"""
        position = self._positions.get(key)

        if position is None:
            position = _json_argument_start(body=self.body, key=key)

            if position < len(self.body):
                self._positions[key] = position

        return position

    def string(self, position: int) -> tuple[str, int, bool] | None:
        """Decode only the newly appended part of a scalar or list string"""
        decoder = self._strings.get(position)

        if decoder is None:
            decoder = _JsonString(start=position)
            self._strings[position] = decoder

        result = decoder.read(body=self.body)

        if result is None:
            return None

        text, end = result
        return text, end, decoder.complete


def _partial_json_argument(preview: ToolArgumentPreview, key: str) -> object:
    """Decode only the requested argument and a bounded list preview"""
    body = preview.body
    position = preview.position(key=key)
    array = position < len(body) and body[position] == "["

    if array:
        position += 1

    decoder = json.JSONDecoder()
    values = []

    while len(values) < 3:
        while position < len(body) and body[position].isspace():
            position += 1

        if position == len(body) or body[position] in "]}":
            break

        if body[position] in "{[":
            break

        parsed = None

        if body[position] == '"':
            parsed = preview.string(position=position)

        if parsed is not None:
            value, position, complete = parsed

            if not complete:
                values.append(value)
                break
        else:
            try:
                value, position = decoder.raw_decode(s=body, idx=position)
            except json.JSONDecodeError:
                if body[position] == '"':
                    values.append(_partial_json_string(fragment=body[position:]))

                break

        values.append(value)

        if not array:
            return value

        while position < len(body) and body[position].isspace():
            position += 1

        if position == len(body) or body[position] != ",":
            break

        position += 1

        if len(values) == 3:
            while position < len(body) and body[position].isspace():
                position += 1

            if position < len(body) and body[position] != "]":
                values.append(None)

    if array:
        return values

    if values:
        return values[0]

    return None


def extract_tool_argument(tool_name: str, preview: ToolArgumentPreview) -> tuple[str, str] | None:
    """Extract the display argument for a partial tool call"""
    body = preview.body

    match tool_name:
        case "shell":
            key = "command"
        case "grep":
            key = "pattern"
        case "create_file" | "patch_file":
            key = "path"
        case _:
            key = tool_title_arg(tool_name=tool_name)

    if key:
        candidates = (key,)
    else:
        candidates = (
            "path",
            "pattern",
            "command",
            "query",
            "queries",
            "url",
            "urls",
            "name",
            "question",
            "action",
        )

    for candidate in candidates:
        if tool_name == "shell" and not body.lstrip().startswith("{"):
            value = body.strip().replace("\\n", "\n")
        else:
            value = _partial_json_argument(preview=preview, key=candidate)

        if value in (None, "", [], {}):
            continue

        if isinstance(value, list):
            preview = ", ".join(str(item) for item in value[:3])

            if len(value) > 3:
                preview += ", …"

            value = preview
        elif isinstance(value, dict):
            continue

        text = str(value).strip()

        if tool_name != "shell":
            text = text.replace("\n", " ")

        return candidate, text

    return None


@dataclass(slots=True)
class PreparedToolPreview:
    """Hold formatted tool content independently of the animation clock"""

    header: Text
    detail: Text | None
    frames: list[str]
    default_frame: str
    heading_style: str

    def render(self, elapsed: float) -> Group:
        """Prefix the prepared preview with the current spinner frame"""
        frame = self.frames[int(elapsed / 0.15) % len(self.frames)] or self.default_frame
        header = Text(no_wrap=self.header.no_wrap, overflow=self.header.overflow)
        header.append(f"{frame} ", style=self.heading_style)
        header.append_text(text=self.header)

        if self.detail is not None:
            return Group(header, self.detail)

        return Group(header)


def prepare_tool_preview(body: str, tool_name: str, primary: tuple[str, str] | None, workdir: str) -> PreparedToolPreview:
    """Format the extracted argument and optional expanded tool detail"""
    display_name, color = tool_display(tool_name=tool_name)
    heading_style = f"{ui_for_render().get(path='styles.strong')} {color}"
    heading_only = tool_name in {"shell", "patch_file"}
    header = Text()

    if heading_only:
        header.no_wrap = True
        header.overflow = "ellipsis"

    header.append(display_name, style=heading_style)

    if primary and primary[1]:
        candidate, argument = primary

        if candidate in {"path", "file", "file_path"}:
            argument = _format_path_for_title(path=argument, workdir=workdir, pluralize=_plural)

        if tool_name == "shell" and not argument.isprintable():
            argument = " ".join(argument.splitlines())

        argument = clip_visible(s=argument, width=ui_for_render().get(path="limits.tool_argument_width"))
        header.append("(", style=heading_style)
        header.append(argument, style=t(role="dim_text"))
        header.append(")", style=heading_style)

    detail = None

    if not heading_only and is_expanded_preview():
        detail = Text(text=body, style=t(role="dim_text"))

    return PreparedToolPreview(
        header=header, detail=detail, frames=spinner_frames(),
        default_frame=ui_for_render().get(path="symbols.active"), heading_style=heading_style,
    )


def render_reasoning_panel(text: str, terminal_width: int | None = None):
    """Build collapsed or expanded reasoning output"""
    muted = t(role="dim_text")
    raw = text

    if not raw.strip():
        return Text("")

    expanded = is_block_full(block_name="reasoning", compact=not is_expanded_preview())
    full = latex_to_unicode(text=raw.strip(), convert_fragment=latex_converter_for_render(), markdown=expanded)
    prefix = ui_for_render().get(path="symbols.thinking_emoji") + " "

    if terminal_width is None:
        try:
            terminal_width = os.get_terminal_size().columns
        except OSError:
            terminal_width = 80

    # Calculate reasoning preview width after the left-side decoration
    available = max(20, terminal_width - 6)

    if not expanded:
        formatted = collapsed_thought_text(text=full, base_style=ui_for_render().get(path="styles.thought"))
        preview, expand_hint = compact_thought_preview(
            text=formatted.plain,
            prefix=prefix,
            terminal_width=terminal_width,
            available=available,
        )
        summary = Text(prefix, style=muted)
        summary.append_text(formatted[: len(preview)])

        if expand_hint is not None:
            if preview:
                summary.append(" ", style=ui_for_render().get(path="styles.thought"))

            append_expand_hint(
                target=summary,
                hint=expand_hint,
                base_style=ui_for_render().get(path="styles.thought"),
            )

        return summary

    body = ThoughtMarkdown(markup=full, style=muted)
    lead = Text(text=prefix, style=muted)
    content = Table.grid(padding=tuple(ui_for_render().get(path="paddings.stream")), expand=True)
    content.add_column(width=ui_for_render().get(path="limits.reasoning_gutter_width"))
    content.add_column(ratio=1)
    content.add_row(lead, body)
    return content


def render_live_group(
    reasoning_text: str = "", terminal_width: int | None = None,
) -> Group:
    """Build the live reasoning group"""
    parts = []

    if reasoning_text and reasoning_text.strip():
        parts.append(
            render_reasoning_panel(
                text=reasoning_text, terminal_width=terminal_width,
            )
        )

    return Group(*parts)
