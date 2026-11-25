import json
import os
import re

from rich.console import Group
from rich.table import Table
from rich.text import Text

from necli.interfaces.cli.ui.agent.think_view import (
    append_expand_hint,
    collapsed_thought_text,
    compact_thought_preview,
)
from necli.interfaces.cli.ui.configuration.legacy_read import is_block_full_for_render as is_block_full
from necli.interfaces.cli.ui.configuration.i18n import plural as _plural
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.agent.markdown import ThoughtMarkdown
from necli.interfaces.cli.ui.agent.tool_read_model import format_path_for_title as _format_path_for_title
from necli.interfaces.cli.ui.agent.tool_view import (
    is_expanded_preview,
    tool_display,
    tool_title_arg,
)
from necli.interfaces.cli.ui.agent.projection_context import latex_converter_for_render
from necli.interfaces.cli.ui.formatting import latex_to_unicode
from necli.application.workspace_context import get_working_dir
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


def _partial_json_argument(body: str, key: str) -> object:
    """Decode only the requested argument and a bounded list preview"""
    position = _json_argument_start(body=body, key=key)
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


def _partial_tool_primary_argument(
    body: str, tool_name: str, attrs_header: str = ""
) -> tuple[str, str] | None:
    """Extract the display argument for a partial tool call"""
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
            value = _partial_json_argument(body=body, key=candidate)

        if value in (None, "", [], {}):
            # Match one quoted tool attribute such as path="value"
            attr = re.search(
                rf'\b{re.escape(candidate)}\s*=\s*"((?:\\.|[^"\\])*)',
                attrs_header,
            )

            if attr:
                value = attr.group(1)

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

        if candidate in {"path", "file", "file_path"}:
            text = _format_path_for_title(
                path=text,
                workdir=get_working_dir(),
                pluralize=lambda *, count, singular, plural: _plural(
                    count, singular, plural
                ),
            )

        if tool_name != "shell":
            text = clip_visible(s=text, width=ui_for_render().get(path="limits.tool_argument_width"))

        return candidate, text

    return None


def render_partial_tool(
    body,
    tool_name,
    spinner_frame="",
    attrs_header="",
):
    """Build the compact live preview for a partial tool call"""
    display_name, color = tool_display(
        tool_name=tool_name,
    )
    primary = _partial_tool_primary_argument(
        body=body,
        tool_name=tool_name,
        attrs_header=attrs_header,
    )
    heading_only = tool_name in {"shell", "patch_file"}
    header = Text()

    if heading_only:
        header.no_wrap = True
        header.overflow = "ellipsis"

    header.append(f"{spinner_frame or ui_for_render().get(path='symbols.active')} ", style=f"{ui_for_render().get(path='styles.strong')} {color}")
    header.append(display_name, style=f"{ui_for_render().get(path='styles.strong')} {color}")

    if primary and primary[1]:
        _, argument = primary

        if tool_name == "shell":
            argument = clip_visible(s=" ".join(argument.splitlines()), width=ui_for_render().get(path="limits.tool_argument_width"))

        header.append("(", style=f"{ui_for_render().get(path='styles.strong')} {color}")
        header.append(argument, style=t(role="dim_text"))
        header.append(")", style=f"{ui_for_render().get(path='styles.strong')} {color}")

    if not heading_only and is_expanded_preview():
        return Group(header, Text(text=body, style=t(role="dim_text")))

    return Group(header)


def render_reasoning_panel(text: str):
    """Build collapsed or expanded reasoning output"""
    muted = t(role="dim_text")
    raw = text

    if not raw.strip():
        return Text("")

    full = latex_to_unicode(text=raw.strip(), convert_fragment=latex_converter_for_render())

    expanded = is_block_full(block_name="reasoning", compact=not is_expanded_preview())
    prefix = ui_for_render().get(path="symbols.thinking_emoji") + " "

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

    body = ThoughtMarkdown(markup=raw, style=muted)
    lead = Text(text=prefix, style=muted)
    content = Table.grid(padding=tuple(ui_for_render().get(path="paddings.stream")), expand=True)
    content.add_column(width=ui_for_render().get(path="limits.reasoning_gutter_width"))
    content.add_column(ratio=1)
    content.add_row(lead, body)
    return content


def render_live_group(
    reasoning_text: str = "",
) -> Group:
    """Build the live reasoning group"""
    parts = []

    if reasoning_text and reasoning_text.strip():
        parts.append(
            render_reasoning_panel(
                text=reasoning_text,
            )
        )

    return Group(*parts)
