import json
import os
import re
import shutil

from rich.console import Group
from rich.table import Table
from rich.text import Text

from necli.interfaces.cli.ui.agent.think_view import (
    append_expand_hint,
    collapsed_thought_text,
    compact_thought_preview,
    render_thinking_summary,
)
from necli.interfaces.cli.ui.configuration.legacy_read import is_block_full_for_render as is_block_full
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import plural as _plural
from necli.interfaces.cli.ui.configuration.i18n import t as tr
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


def _stream_max_lines() -> int:
    """Return the maximum visual height for a compact live block"""
    term_h = shutil.get_terminal_size((80, 24)).lines
    reserved = int(ui_for_render().get(path="live_stream.reserved_lines"))
    min_visible = int(ui_for_render().get(path="live_stream.min_visible_lines"))
    return max(term_h - reserved, min_visible)


def _partial_json_arguments(body: str) -> list[tuple[str, str]]:
    """Extract complete partial JSON argument values"""
    values: list[tuple[str, str]] = []

    # Match a JSON key followed by a complete quoted or bare scalar value
    for match in re.finditer(r'"([^"\\]+)"\s*:\s*(?:"((?:\\.|[^"\\])*)"|([^,}\]\s"]+))', body):
        key, quoted, bare = match.groups()

        if quoted is not None:
            value = quoted
        else:
            value = bare

        values.append((key, value.replace(r"\n", "\n").replace(r"\t", "\t").replace(r"\"", '"')))

    if values:
        return values

    # Match a JSON key followed by an unfinished quoted string at end of input
    partial = re.search(r'"([^"\\]+)"\s*:\s*"((?:\\.|[^"\\])*)$', body)

    if partial:
        return [
            (
                partial.group(1),
                partial.group(2).replace(r"\n", "\n").replace(r"\t", "\t"),
            )
        ]

    return []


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

    parsed: dict = {}
    stripped = body.strip()

    if stripped.startswith("{"):
        try:
            value = json.loads(stripped)

            if isinstance(value, dict):
                parsed = value
        except json.JSONDecodeError:
            parsed = dict(_partial_json_arguments(body=body))
    elif tool_name == "shell" and stripped:
        parsed["command"] = stripped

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
        if not candidate:
            continue

        value = parsed.get(candidate)

        if value in (None, "", [], {}):
            # Match one quoted tool attribute such as path="value"
            attr = re.search(
                rf'\b{re.escape(candidate)}\s*=\s*"((?:\\.|[^"\\])*)',
                attrs_header,
            )

            if attr:
                value = attr.group(1)

        if value in (None, "", [], {}):
            # Match one quoted JSON argument, including an unfinished array value
            partial = re.search(
                rf'"{re.escape(candidate)}"\s*:\s*(?:\[\s*)?"((?:\\.|[^"\\])*)',
                body,
            )

            if partial:
                value = partial.group(1)

        if value in (None, "", [], {}):
            continue

        if isinstance(value, list):
            value = ", ".join(str(item) for item in value[:3])

            if len(parsed.get(candidate, [])) > 3:
                value += ", …"
        elif isinstance(value, dict):
            continue

        text = str(value).strip()

        if tool_name == "shell":
            text = text.replace("\\n", "\n")
        else:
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
    header = Text()
    header.append(f"{spinner_frame or ui_for_render().get(path='symbols.active')} ", style=f"{ui_for_render().get(path='styles.strong')} {color}")
    header.append(display_name, style=f"{ui_for_render().get(path='styles.strong')} {color}")

    if primary and primary[1]:
        header.append("(", style=f"{ui_for_render().get(path='styles.strong')} {color}")
        header.append(primary[1], style=f"{ui_for_render().get(path='styles.strong')} {color}")
        header.append(")", style=f"{ui_for_render().get(path='styles.strong')} {color}")

    return Group(header)


def render_reasoning_panel(text: str, streaming: bool = False, elapsed: float | None = None):
    """Build collapsed or expanded reasoning output"""
    muted = t(role="dim_text")
    emoji = ui_for_render().get(path="symbols.thinking_emoji")
    label = tr(key="status.thinking")

    raw = text

    if not raw.strip():
        return Text("")

    full = latex_to_unicode(text=raw.strip(), convert_fragment=latex_converter_for_render())

    if streaming:
        return render_thinking_summary(text=full, elapsed=elapsed)

    expanded = is_block_full(block_name="reasoning", compact=not is_expanded_preview())
    header = Text()
    header.append(f"{emoji} {label}", style=t(role="dim_alt"))
    prefix = ui_for_render().get(path="symbols.summary_prefix")

    try:
        terminal_width = os.get_terminal_size().columns
    except OSError:
        terminal_width = 80

    # Calculate reasoning preview width after the left-side decoration
    available = max(20, terminal_width - 6)

    if not expanded:
        if elapsed is not None:
            header.append(" ")
            header.append(
                Text(
                    format_duration(seconds=max(1, elapsed)),
                    style=t(role="success"),
                )
            )

        formatted = collapsed_thought_text(text=full, base_style=ui_for_render().get(path="styles.thought"))
        preview, expand_hint = compact_thought_preview(
            text=formatted.plain,
            prefix=prefix,
            terminal_width=terminal_width,
            available=available,
        )
        summary = Text("  " + prefix, style=muted)
        summary.append_text(formatted[: len(preview)])

        if expand_hint is not None:
            if preview:
                summary.append(" ", style=ui_for_render().get(path="styles.thought"))

            append_expand_hint(
                target=summary,
                hint=expand_hint,
                base_style=ui_for_render().get(path="styles.thought"),
            )

        return Group(header, summary)

    body = ThoughtMarkdown(markup=raw, style=muted)
    lead = Text("   " + prefix, style=muted)
    content = Table.grid(padding=tuple(ui_for_render().get(path="paddings.stream")), expand=True)
    content.add_column(width=ui_for_render().get(path="limits.reasoning_gutter_width"))
    content.add_column(ratio=1)
    content.add_row(lead, body)
    return Group(header, content)


def render_live_group(
    reasoning_text: str = "",
    reasoning_elapsed: float | None = None,
) -> Group:
    """Build the live reasoning group"""
    parts = []

    if reasoning_text and reasoning_text.strip():
        parts.append(
            render_reasoning_panel(
                text=reasoning_text,
                streaming=True,
                elapsed=reasoning_elapsed,
            )
        )

    return Group(*parts)
