import re
import textwrap
from difflib import SequenceMatcher
from itertools import accumulate, groupby

from rich.console import Group
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import plan_view
from necli.interfaces.cli.ui.agent.projection_context import (
    get_cli_projection,
    latex_converter_for_render,
)
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.shared.localization import Localization

console = plan_view.console

class _RenderTokenCounter:
    """Count display-only tokens with the run-owned counter if available."""

    def __init__(self, *, counter=None) -> None:
        self.counter = counter

    def count(self, *, text: str, model: str = "") -> int:
        try:
            if self.counter is not None:
                return self.counter.count(text=text, model=model)
            # No accounting is performed by renderers without a run-owned counter.
            return max(1, (len(text) + 3) // 4) if text else 0
        except RuntimeError as exc:
            if "optional tiktoken package" not in str(exc):
                raise
            # This is a UI hint, not the recorded usage used for accounting.
            return max(1, (len(text) + 3) // 4) if text else 0


def _render_dependencies() -> tuple[UiDependencies, object]:
    """Resolve renderer dependencies from the current run, never another process-wide run."""
    shell = get_shell()
    if shell is not None:
        ui = shell.ui
    else:
        settings = current_ui_settings()
        ui = UiDependencies(settings=settings, localization=Localization(settings=settings), display=None)

    projection = get_cli_projection()
    ctx = None if projection is None else projection.context
    counter = None if ctx is None else getattr(ctx, "token_counter", None)
    return ui, _RenderTokenCounter(counter=counter)



def render_store_for_output():
    """Find the render store belonging to the current presentation context."""
    projection = get_cli_projection()
    return None if projection is None else plan_view.render_store_for_output(projection=projection)


def print_static(*, renderable):
    """Emit terminal output without referencing another run's projection."""
    projection = get_cli_projection()
    if projection is None:
        shell = get_shell()
        if shell is not None:
            shell.print_static(renderable=renderable)
        else:
            console.print(renderable)
    else:
        plan_view.print_static(shell=get_shell(), projection=projection, renderable=renderable)


def print_block(*, renderable):
    """Emit a top-level renderable into the owned projection if present."""
    projection = get_cli_projection()
    if projection is None:
        print_static(renderable=renderable)
    else:
        plan_view.print_block(shell=get_shell(), projection=projection, renderable=renderable)


def set_replay_active(*, active: bool) -> None:
    """Set replay mode only on the context-bound projection."""
    projection = get_cli_projection()
    if projection is not None:
        projection.replay_active = active


def set_static_capture(*, target) -> None:
    """Set the current projection's capture sink."""
    projection = get_cli_projection()
    if projection is not None:
        projection.static_capture = target


def get_static_capture():
    """Return the current projection's capture sink, if any."""
    projection = get_cli_projection()
    return None if projection is None else projection.static_capture


def show_plan_update(*, plan, action="", focus_index=None):
    """Render one plan event with the current projection and presentation view."""
    projection = get_cli_projection()
    if projection is not None:
        plan_view.show_plan_update(
            plan=plan, action=action, focus_index=focus_index, shell=get_shell(),
            projection=projection, ui=_render_dependencies()[0],
        )
from necli.application.workspace_context import get_working_dir, resolve_path
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from necli.interfaces.cli.ui.agent.renderer_primitives import (
    HiddenLines,
    limit_tool_output,
    tool_summary_prefix,
)
from necli.interfaces.cli.ui.agent.renderer_primitives import (
    create_background_row as _create_background_row,
)
from necli.interfaces.cli.ui.agent.renderer_primitives import (
    wrap_styled_text as _wrap_styled_text,
)
from necli.interfaces.cli.ui.agent.tool_read_model import (
    format_path_for_title as _format_path_for_title,
)
from necli.interfaces.cli.ui.agent.tool_read_model import (
    prepare_display_args,
    tool_title_arg,
)
from necli.interfaces.cli.ui.agent.tool_read_model import (
    relative_display_path as _relative_display_path,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    compact_summary_line as _compact_summary_line,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    compact_title_text as _compact_title_text,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    file_link_style as _renderer_file_link_style,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    format_elapsed as _renderer_format_elapsed,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    format_tool_tokens as _renderer_format_tokens,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    tasks_preview,
)
from necli.interfaces.cli.ui.configuration.i18n import plural as _plural
from necli.interfaces.cli.ui.configuration.i18n import t as _i18n
from necli.interfaces.cli.ui.configuration.legacy_read import (
    is_block_full_for_render as is_block_full,
)
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.formatting import (
    escape_md_underscores,
    format_tokens,
    latex_to_unicode,
)
from necli.interfaces.cli.ui.syntax import EXT_LEXER_MAP, highlight_lines
from necli.interfaces.cli.ui.text_layout import visible_width
from necli.interfaces.cli.ui.text_styles import styled_count_text


def _store_tool(call, result, subtitle: str = "") -> None:
    """Store one completed or incomplete tool render event"""
    store = render_store_for_output()

    if store is None:
        return

    if result is None:
        store.add_command_only(call=call, subtitle=subtitle)
    else:
        store.add_tool(call=call, result=result, subtitle=subtitle)


def _store_scan_group(pairs: list[tuple[ToolCall, ToolResult]]) -> None:
    """Store one combined read and grep render event"""
    store = render_store_for_output()

    if store is None:
        return

    store.add_scan_group(pairs=pairs)


def _store_command(cmd: str, tool_name: str, args: dict, subtitle: str = "") -> None:
    """Store one tool command without a result"""
    store = render_store_for_output()

    if store is None:
        return

    call = ToolCall(command=cmd, tool_name=tool_name, args=dict(args))
    store.add_command_only(call=call, subtitle=subtitle)


def _store_assistant(text: str, subtitle: str = "", message_num: int = 0) -> None:
    """Store one assistant response block"""
    store = render_store_for_output()

    if store is None:
        return

    store.add_assistant_block(
        text=text,
        subtitle=subtitle,
        message_num=message_num,
    )


def compact_head_lines() -> int:
    """Return the configured compact preview head length"""
    return int(ui_for_render().get(path="limits.compact_head_lines"))


def compact_tail_lines() -> int:
    """Return the configured compact preview tail length"""
    return int(ui_for_render().get(path="limits.compact_tail_lines"))


def spinner_frames() -> list[str]:
    """Return the configured spinner animation frames"""
    return ui_for_render().get(path="spinner.frames")


def _resolve_color(entry: dict) -> str:
    """Resolve a direct or role-based display color"""
    direct = entry.get("color")

    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    role = entry["color_role"]
    return t(role=role)


def _tool_display_entry(tool_name: str) -> tuple[str, str] | None:
    """Resolve configured display metadata for a built-in tool"""
    entry = ui_for_render().get(path=f"tools.{tool_name}")

    if not isinstance(entry, dict):
        return None

    entry = ui_for_render().tool(name=tool_name)
    emoji = entry["emoji"]
    label = entry["label"]
    display_name = f"{emoji} {label}".strip()
    return (display_name, _resolve_color(entry=entry))


def _mcp_display_for(tool_name: str) -> tuple[str, str] | None:
    """Resolve display metadata for an MCP tool"""
    if not tool_name.startswith("mcp__"):
        return None

    rest = tool_name[5:]

    if "__" not in rest:
        return None

    server, tname = rest.split("__", 1)
    info = ui_for_render().mcp_display(server=server, tool=tname)
    emoji = info["emoji"]
    label = info["label"]
    return (
        f"{emoji} {label}".strip(),
        _resolve_color(entry=info),
    )


def tool_display(*, tool_name: str) -> tuple[str, str]:
    """Return configured metadata for named, MCP and generic tools"""
    entry = _tool_display_entry(tool_name=tool_name)

    if entry is None:
        entry = _mcp_display_for(tool_name=tool_name)

    if entry is None:
        metadata = ui_for_render().tool(name=tool_name)
        return (
            f"{metadata['emoji']} {metadata['label']}".strip(),
            _resolve_color(entry=metadata),
        )

    return entry


def _w() -> int:
    """Return the active bounded render width"""
    return min(int(ui_for_render().get(path="limits.max_width")), console.width)


def show_command(
    cmd: str,
    tool_name: str = "shell",
    args: dict | None = None,
    subtitle: str = "",
    *,
    skipped: bool = False,
):
    """Render and store one tool command"""
    if tool_name == "plan":
        return

    if args is None:
        args = {}

    _store_command(
        cmd=cmd,
        tool_name=tool_name,
        args=args,
        subtitle=subtitle,
    )
    _show_tool_compact(
        call=None,
        result=None,
        cmd=cmd,
        tool_name=tool_name,
        args=args,
        skipped=skipped or "skipped" in subtitle.lower(),
    )


def is_block_expanded(block_name: str) -> bool:
    """Return whether a named block is expanded in the current display mode"""
    return is_block_full(block_name=block_name, compact=not is_expanded_preview())


def set_expanded_preview(active: bool) -> None:
    """Set compact-preview expansion only for the bound CLI projection."""
    projection = get_cli_projection()
    if projection is not None:
        projection.expanded_preview = bool(active)


def is_expanded_preview() -> bool:
    """Read compact-preview expansion from the bound CLI projection."""
    projection = get_cli_projection()
    return bool(projection.expanded_preview) if projection is not None else False


def _preview_limit() -> int | None:
    """Return the default compact preview limit"""
    if is_expanded_preview():
        return None

    return int(ui_for_render().get(path="limits.compact_preview_lines"))


def _render_summary_prefix() -> str:
    """Read the tool summary prefix from the active theme"""
    ui = ui_for_render()
    return tool_summary_prefix(
        marker=ui.get(path="symbols.summary_prefix"),
        indent=ui.get(path="spacing.tool_summary_indent"),
        gap=ui.get(path="spacing.tool_summary_gap"),
    )


def _compact_preview_content(
    tool_name: str, args: dict, result: ToolResult | None
) -> list | None:
    """Build rich compact-preview rows for a completed tool call"""
    if tool_name == "subagent" and args.get("phases"):
        rows = []
        phases = args["phases"]

        for index, phase in enumerate(iterable=phases, start=1):
            scout = sum(task.get("role", "implement") == "scout" for task in phase["tasks"])
            verify = sum(task.get("role") == "verify" for task in phase["tasks"])
            implement = len(phase["tasks"]) - scout - verify

            if index == len(phases):
                branch = "└"
            else:
                branch = "├"

            name = phase.get("name", f"Phase {index}").strip()
            separator = ui_for_render().get(path="symbols.separator")
            counts = []

            for count, symbol in ((scout, "⌕"), (implement, "⚒"), (verify, "✓")):
                if count > 0:
                    counts.append(f"{count}{symbol}")

            rows.append(
                Text(
                    separator.join([f"  {branch} {name}", *counts]),
                    style=t(role="dim_text"),
                )
            )

        return rows

    if tool_name == "patch_file" and result is not None:
        if "No changes in" in (result.output or ""):
            return None

        if result.patch_changes:
            return _compact_patch_preview(args=args, result=result)

    if tool_name == "create_file" and isinstance(args.get("content"), str):
        content = args["content"]
        lines = content.split("\n")

        if lines and lines[-1] == "":
            lines = lines[:-1]

        total = len(lines)

        if total == 0:
            return None

        out: list = []
        n = content.count("\n")

        if content and not content.endswith("\n"):
            n += 1

        summary_prefix = _render_summary_prefix()
        out.append(
            Text(
                f"{summary_prefix}{_i18n(key='compact.lines_n', n=n)}",
                style=t(role="info"),
            )
        )

        path = args.get("path", "")
        # Match the final filename extension for syntax highlighting
        ext_m = re.match(r".*\.(\w+)$", path or "")

        if ext_m:
            lexer = EXT_LEXER_MAP.get(ext_m.group(1).lower(), "text")
        else:
            lexer = "text"

        if is_block_expanded(block_name=tool_name):
            limit = None
        else:
            limit = _preview_limit()

        if limit is None:
            head = lines
        else:
            head = lines[:limit]

        num_w = len(str(total))
        gutter = " " * visible_width(s=summary_prefix)
        number_gap = ui_for_render().get(path="spacing.file_preview_line_number_gap")
        preview_width = console.width - ui_for_render().get(path="spacing.file_preview_right_margin")
        code_width = max(1, preview_width - len(gutter) - num_w - number_gap)

        for i, code in enumerate(highlight_lines(lines=lines, lexer=lexer)[:len(head)], start=1):
            num = Text(f"{gutter}{str(i).rjust(num_w)}{' ' * number_gap}", style=t(role="fg_primary"))
            wrapped = _wrap_styled_text(text=code, width=code_width, console=console)

            for index, segment in enumerate(wrapped):
                if index == 0:
                    row_prefix = num
                else:
                    row_prefix = Text(" " * visible_width(s=num.plain))

                out.append(
                    _create_background_row(
                        prefix=row_prefix,
                        text=segment,
                        width=code_width,
                        console=console,
                        erase_to_end=False,
                    )
                )

        if total > len(head):
            rest = total - len(head)
            out.append(HiddenLines(count=rest))

        return out

    if tool_name == "tasks" and result is not None and result.status == "ok":
        ui, _ = _render_dependencies()
        return tasks_preview(result=result, expanded=is_block_expanded(block_name=tool_name), ui=ui)

    if tool_name == "shell" and result is not None:
        output = (result.output or "").rstrip("\n")

        if not output:
            return None

        lines = output.split("\n")
        total = len(lines)

        if is_block_expanded(block_name=tool_name):
            limit = None
        else:
            limit = int(ui_for_render().get(path="limits.compact_preview_lines_shell"))

        failed = result.status != "ok"

        if limit is None or total <= limit:
            head = lines
            offset = 0
        elif failed:
            head = lines[-limit:]
            offset = total - limit
        else:
            head = lines[:limit]
            offset = 0

        out: list = []

        if offset > 0:
            out.append(HiddenLines(count=offset))

        summary_prefix = _render_summary_prefix()

        for index, ln in enumerate(iterable=head):
            if index == 0 and offset == 0:
                prefix = Text(
                    text=summary_prefix,
                    style=t(role="fg_primary"),
                )
            else:
                prefix = Text(
                    text=" " * visible_width(s=summary_prefix),
                    style=t(role="fg_primary"),
                )

            out.append(prefix + Text.from_ansi(text=ln))

        if offset == 0 and total > len(head):
            rest = total - len(head)
            out.append(HiddenLines(count=rest))

        return out

    if tool_name == "web_search" and result is not None and result.status == "ok":
        queries = args.get("queries")

        if isinstance(queries, list):
            queries = [str(query).strip() for query in queries if str(query).strip()]
        else:
            queries = []

        if not queries:
            # Match web-search query headers such as "[Query 1: text]"
            queries = re.findall(r"(?m)^\[Query \d+: (.*)\]$", result.output or "")

        if len(queries) < 2:
            return None

        summary_prefix = _render_summary_prefix()

        if not is_block_expanded(block_name=tool_name):
            return [
                styled_count_text(
                    message=_i18n(key="compact.queries_n", n=len(queries)),
                    n=len(queries),
                    prefix=summary_prefix,
                    base_style=t(role="dim_text"),
                    number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                )
            ]

        out: list = []
        continuation = " " * visible_width(s=summary_prefix)

        for i, query in enumerate(queries):
            if i == 0:
                prefix = summary_prefix
            else:
                prefix = continuation

            out.append(Text(f"{prefix}{query}", style=t(role="info")))

        return out

    if tool_name == "read" and result is not None:
        out = _compact_read_preview(result=result, args=args)

        if out is not None:
            return out

    return None


def _compact_read_preview(result: ToolResult, args: dict | None = None) -> list | None:
    """Build the expanded preview for one or more read results"""
    if not is_block_expanded(block_name="read"):
        return None

    if result.data.get("line_count") is not None:
        return None

    output = (result.output or "").strip()

    if not output:
        return None

    lines = output.split("\n")

    if args and args.get("path") and not args.get("_combined_read_count"):
        path = str(args["path"])
        line = Text(_render_summary_prefix(), style=t(role="info"))
        line.append(
            _relative_display_path(path=path, workdir=get_working_dir()),
            style=_renderer_file_link_style(raw_path=path, base_color="info", resolve_path=resolve_path),
        )

        return [line]

    info_texts: list[str] = []

    for ln in lines:
        s = ln.strip()

        if not s:
            continue

        if s.startswith("[") and s.endswith("]") and ("·" in s or "directory" in s):
            info_texts.append(s[1:-1])
        else:
            continue

    if not info_texts:
        return None

    out: list = []
    summary_prefix = _render_summary_prefix()
    continuation = " " * visible_width(s=summary_prefix)

    for i, txt in enumerate(info_texts):
        if i == 0:
            prefix = summary_prefix
        else:
            prefix = continuation

        sep = txt.rfind("·")

        if sep >= 0:
            path_part = txt[:sep].strip()
            suffix_part = txt[sep + 1 :].strip()
        else:
            path_part = txt
            suffix_part = ""

        line = Text()
        line.append(prefix, style=t(role="info"))

        if path_part:
            line.append(
                _relative_display_path(path=path_part, workdir=get_working_dir()),
                style=_renderer_file_link_style(raw_path=path_part, base_color="info", resolve_path=resolve_path),
            )

        if suffix_part:
            line.append(f"{ui_for_render().get(path='symbols.separator')}{suffix_part}", style=t(role="info"))

        out.append(line)

    if out:
        return out

    return None


def _patch_line_tokens(*, line: str) -> list[str]:
    """Keep words, identifiers and numbers whole while comparing punctuation and spaces individually"""
    tokens = []

    for is_word, chars in groupby(line, key=lambda char: char.isalnum() or char == "_"):
        if is_word:
            tokens.append("".join(chars))
        else:
            tokens.extend(chars)

    return tokens


def _underline_patch_edits(*, old_line: Text, new_line: Text) -> None:
    """Underline changed spans on both sides without overriding their colors"""
    old_tokens = _patch_line_tokens(line=old_line.plain)
    new_tokens = _patch_line_tokens(line=new_line.plain)
    old_offsets = list(accumulate(map(len, old_tokens), initial=0))
    new_offsets = list(accumulate(map(len, new_tokens), initial=0))

    for tag, old_start, old_end, new_start, new_end in SequenceMatcher(
        a=old_tokens, b=new_tokens, autojunk=False,
    ).get_opcodes():
        if tag == "equal":
            continue

        old_line.stylize(style="underline", start=old_offsets[old_start], end=old_offsets[old_end])
        new_line.stylize(style="underline", start=new_offsets[new_start], end=new_offsets[new_end])


def _compact_patch_preview(args: dict, result: ToolResult) -> list:
    """Build a patch_file diff preview that preserves each applied hunk as a unit"""
    out: list = []

    summary_parts = []

    for sign, key in (("+", "added_lines"), ("-", "removed_lines"), ("~", "changed_lines")):
        count = result.data.get(key)

        if count:
            summary_parts.append(f"{sign}{count}")

    file_path = str(args.get("path", "") or "")
    # Match the final filename extension for syntax highlighting
    ext = re.match(r".*\.(\w+)$", file_path)

    if ext:
        lexer = EXT_LEXER_MAP.get(ext.group(1).lower(), "text")
    else:
        lexer = "text"

    hunks: list[dict] = []
    for change in result.patch_changes or []:
        if not isinstance(change, dict):
            continue

        hunks.append(
            {
                "patch_index": int(change.get("patch_index", 0)),
                "failed": bool(change.get("failed", False)),
                "old_start": int(change.get("old_start", 1) or 1),
                "new_start": int(change.get("new_start", change.get("old_start", 1)) or 1),
                "old_lines": [str(v) for v in (change.get("old_lines") or [])],
                "new_lines": [str(v) for v in (change.get("new_lines") or [])],
                "before_start": int(change.get("before_start", 1) or 1),
                "before_new_start": int(change.get("before_new_start", 1) or 1),
                "before_lines": [str(v) for v in (change.get("before_lines") or [])],
                "after_old_start": int(change.get("after_old_start", 1) or 1),
                "after_new_start": int(change.get("after_new_start", 1) or 1),
                "after_lines": [str(v) for v in (change.get("after_lines") or [])],
                "old_prefix": str(change.get("old_prefix", "")),
                "new_prefix": str(change.get("new_prefix", "")),
                "old_suffix": str(change.get("old_suffix", "")),
                "new_suffix": str(change.get("new_suffix", "")),
            }
        )

    if not summary_parts and not hunks:
        return out

    summary_prefix = _render_summary_prefix()

    if summary_parts:
        out.append(Text(f"{summary_prefix}{' '.join(summary_parts)}", style=t(role="warning")))

    if not hunks:
        return out

    groups: list[list[dict]] = []

    for hunk in hunks:
        hunk["connected"] = False

        if groups:
            previous = groups[-1][-1]
            overlap = (
                previous["after_new_start"]
                + len(previous["after_lines"])
                - hunk["before_new_start"]
            )
            hunk["connected"] = (
                previous["patch_index"] == hunk["patch_index"]
                and not previous["failed"]
                and not hunk["failed"]
                and overlap >= 0
            )

            if hunk["connected"]:
                prefix = "".join(f"{line}\n" for line in hunk["before_lines"][:overlap])
                hunk["before_lines"] = hunk["before_lines"][overlap:]
                hunk["before_start"] += overlap
                hunk["before_new_start"] += overlap
                hunk["old_prefix"] += prefix
                hunk["new_prefix"] += prefix

        if not hunk["connected"]:
            groups.append([])

        groups[-1].append(hunk)

    for group in groups:
        line_groups = ("before_lines", "old_lines", "new_lines", "after_lines")
        dedented = textwrap.dedent(
            "\n".join(
                line for hunk in group for key in line_groups for line in hunk[key]
            )
        ).split("\n")
        offset = 0

        for hunk in group:
            for key in line_groups:
                count = len(hunk[key])
                hunk[key] = dedented[offset : offset + count]
                offset += count

    for hunk in hunks:
        for side in ("old", "new"):
            keys = ("before_lines", f"{side}_lines", "after_lines")
            highlighted = highlight_lines(
                lines=[line for key in keys for line in hunk[key]],
                lexer=lexer,
                prefix=hunk[f"{side}_prefix"],
                suffix=hunk[f"{side}_suffix"],
            )
            offset = 0

            for key in keys:
                count = len(hunk[key])
                hunk[f"{side}_{key}_styled"] = highlighted[offset:offset + count]
                offset += count

    total_rows = sum(
        len(hunk["old_lines"]) + len(hunk["new_lines"])
        for hunk in hunks
        if not hunk["failed"]
    )

    remaining_chars = None

    if is_block_expanded(block_name="patch_file"):
        limit = None
    else:
        limit = _preview_limit()
        remaining_chars = int(ui_for_render().get(path="limits.compact_preview_chars"))

        remaining_chars -= sum(len(row) for row in out)

    if limit is None:
        remaining = total_rows
    else:
        remaining = max(0, int(limit))

    bg_del = t(role="diff_del_bg")
    bg_add = t(role="diff_add_bg")
    fg_del = t(role="diff_del_fg")
    fg_add = t(role="diff_add_fg")
    prefix_del = str(ui_for_render().get(path="diff_colors.prefix_delete"))
    prefix_add = str(ui_for_render().get(path="diff_colors.prefix_add"))
    hunk_separator = str(ui_for_render().get(path="symbols.patch_hunk_separator"))
    mode = ui_for_render().get(path="diff.mode")
    underline = ui_for_render().get(path="diff.underline")

    if mode == "side_by_side":
        hunk_separator = ui_for_render().get(path="symbols.ellipsis")

    max_num = max(
        [1]
        + [h["old_start"] + max(0, len(h["old_lines"]) - 1) for h in hunks]
        + [h["new_start"] + max(0, len(h["new_lines"]) - 1) for h in hunks]
        + [h["before_new_start"] + max(0, len(h["before_lines"]) - 1) for h in hunks]
        + [h["after_new_start"] + max(0, len(h["after_lines"]) - 1) for h in hunks]
        + [h["after_old_start"] + max(0, len(h["after_lines"]) - 1) for h in hunks]
    )
    num_w = len(str(max_num))
    gutter = " " * visible_width(s=summary_prefix)
    number_gap = " " * ui_for_render().get(path="spacing.file_preview_line_number_gap")
    preview_width = console.width - ui_for_render().get(path="spacing.file_preview_right_margin")
    side_by_side = mode == "side_by_side" and console.width >= ui_for_render().get(
        path="limits.patch_side_by_side_min_width",
    )

    def _inline_row(number: int, line: Text, sign: str, fg: str, bg: str) -> list[Text]:
        """Build wrapped inline diff rows"""
        prefix = Text(f"{gutter}{str(number).rjust(num_w)}{number_gap}", style=t(role="fg_primary"))
        sign_text = Text(sign, style=f"{ui_for_render().get(path='styles.strong')} {fg} on {bg}")
        body_width = max(
            1,
            preview_width - visible_width(s=prefix.plain) - visible_width(s=sign),
        )
        rows = []

        for index, body in enumerate(
            _wrap_styled_text(text=line.copy(), width=body_width, console=console)
        ):
            body.stylize(f"on {bg}")

            if visible_width(s=body.plain) < body_width:
                body.append(
                    " " * (body_width - visible_width(s=body.plain)),
                    style=f"on {bg}",
                )

            if index == 0:
                rows.append(prefix + sign_text + body)
            else:
                continuation = Text(" " * visible_width(s=prefix.plain))
                continuation.append(" " * visible_width(s=sign), style=f"on {bg}")
                rows.append(continuation + body)

        return rows

    separator = str(ui_for_render().get(path="symbols.diff_separator"))
    new_prefix_width = num_w + len(number_gap)
    old_prefix_width = len(gutter) + new_prefix_width
    delete_width = visible_width(s=prefix_del)
    add_width = visible_width(s=prefix_add)
    separator_width = visible_width(s=separator)
    side_fixed = old_prefix_width + delete_width + separator_width + new_prefix_width + add_width
    old_cell_width, extra_cell = divmod(max(2, preview_width - side_fixed), 2)
    new_cell_width = old_cell_width + extra_cell
    side_separator_column = old_prefix_width + delete_width + old_cell_width + separator_width // 2

    def _side_row(
        old_number: int | None,
        old_line: Text | None,
        new_number: int | None,
        new_line: Text | None,
        unchanged: bool = False,
    ) -> list[Text]:
        """Build wrapped side-by-side diff or context rows"""
        if unchanged:
            old_sign = " " * delete_width
            new_sign = " " * add_width
            old_style = new_style = ""
            old_background = new_background = ""
        else:
            old_sign = prefix_del
            new_sign = prefix_add
            old_style = f"{ui_for_render().get(path='styles.strong')} {fg_del} on {bg_del}"
            new_style = f"{ui_for_render().get(path='styles.strong')} {fg_add} on {bg_add}"
            old_background = f"on {bg_del}"
            new_background = f"on {bg_add}"

        if old_number is None:
            old_bodies: list[Text | None] = [None]
        else:
            old_bodies = list(
                _wrap_styled_text(text=old_line.copy(), width=old_cell_width, console=console)
            )

        if new_number is None:
            new_bodies: list[Text | None] = [None]
        else:
            new_bodies = list(
                _wrap_styled_text(text=new_line.copy(), width=new_cell_width, console=console)
            )

        rows = []

        for index in range(max(len(old_bodies), len(new_bodies))):
            row = Text()

            if index >= len(old_bodies) or old_bodies[index] is None:
                row.append(" " * (old_prefix_width + delete_width + old_cell_width))
            else:
                if index == 0:
                    row.append(
                        f"{gutter}{str(old_number).rjust(num_w)}{number_gap}",
                        style=t(role="fg_primary"),
                    )
                    row.append(old_sign, style=old_style)
                else:
                    row.append(" " * old_prefix_width)
                    row.append(" " * delete_width, style=old_background)

                old_body = old_bodies[index]
                old_body.stylize(old_background)

                if visible_width(s=old_body.plain) < old_cell_width:
                    old_body.append(
                        " " * (old_cell_width - visible_width(s=old_body.plain)),
                        style=old_background,
                    )

                row.append_text(old_body)

            row.append(separator, style=ui_for_render().get(path="styles.secondary"))

            if index >= len(new_bodies) or new_bodies[index] is None:
                row.append(" " * (new_prefix_width + add_width + new_cell_width))
            else:
                if index == 0:
                    row.append(
                        f"{str(new_number).rjust(num_w)}{number_gap}",
                        style=t(role="fg_primary"),
                    )
                    row.append(new_sign, style=new_style)
                else:
                    row.append(" " * new_prefix_width)
                    row.append(" " * add_width, style=new_background)

                new_body = new_bodies[index]
                new_body.stylize(new_background)

                if visible_width(s=new_body.plain) < new_cell_width:
                    new_body.append(
                        " " * (new_cell_width - visible_width(s=new_body.plain)),
                        style=new_background,
                    )

                row.append_text(new_body)

            rows.append(row)

        return rows

    def _context_row(old_number: int, new_number: int, old_line: Text, new_line: Text) -> list[Text]:
        """Build wrapped unchanged context using the active diff layout"""
        if side_by_side:
            return _side_row(
                old_number=old_number,
                old_line=old_line,
                new_number=new_number,
                new_line=new_line,
                unchanged=True,
            )

        prefix = Text(
            f"{gutter}{str(new_number).rjust(num_w)}{number_gap}{' ' * add_width}",
            style=t(role="fg_primary"),
        )
        body_width = max(1, preview_width - visible_width(s=prefix.plain))
        rows = []

        for index, body in enumerate(
            _wrap_styled_text(text=new_line.copy(), width=body_width, console=console)
        ):
            if index == 0:
                rows.append(prefix + body)
            else:
                rows.append(Text(" " * visible_width(s=prefix.plain)) + body)

        return rows

    def _emit_rows(*, rows: list[Text]) -> None:
        """Append preview rows and track the character budget before final clipping"""
        nonlocal remaining_chars
        out.extend(rows)

        if remaining_chars is not None and remaining_chars > 0:
            remaining_chars -= sum(len(row) for row in rows)

    shown_rows = 0
    rendered_hunks = 0
    old_body_offset = old_prefix_width + len(prefix_del)

    for _hunk_index, hunk in enumerate(hunks):
        old_lines = hunk["old_old_lines_styled"]
        new_lines = hunk["new_new_lines_styled"]
        before_lines = hunk["before_lines"]
        after_lines = hunk["after_lines"]

        if remaining <= 0 and not hunk["failed"]:
            continue

        if rendered_hunks and not hunk["connected"]:
            if side_by_side:
                marker_offset = max(0, side_separator_column - visible_width(s=hunk_separator) // 2)
                marker = (" " * marker_offset) + hunk_separator
            else:
                marker = f"{' ' * (old_prefix_width + add_width)}{hunk_separator}"

            _emit_rows(rows=[Text(marker, style=t(role="dim_text"))])

        rendered_hunks += 1

        if hunk["failed"]:
            _emit_rows(rows=[Text(
                f"{gutter}{_i18n(key='patch.find_not_found', index=hunk['patch_index'])}",
                style=t(role="error"),
            )])
            continue

        for offset in range(len(before_lines)):
            _emit_rows(rows=_context_row(
                old_number=hunk["before_start"] + offset,
                new_number=hunk["before_new_start"] + offset,
                old_line=hunk["old_before_lines_styled"][offset],
                new_line=hunk["new_before_lines_styled"][offset],
            ))

        if side_by_side:
            paired = max(len(old_lines), len(new_lines))

            for offset in range(paired):
                cost = int(offset < len(old_lines)) + int(offset < len(new_lines))

                if cost > remaining:
                    break

                if offset < len(old_lines):
                    old_number = hunk["old_start"] + offset
                    old_line = old_lines[offset]
                else:
                    old_number = None
                    old_line = None

                if offset < len(new_lines):
                    new_number = hunk["new_start"] + offset
                    new_line = new_lines[offset]
                else:
                    new_number = None
                    new_line = None

                if (
                    underline and old_line is not None and new_line is not None
                    and (remaining_chars is None or remaining_chars > old_body_offset)
                ):
                    _underline_patch_edits(old_line=old_line, new_line=new_line)

                _emit_rows(
                    rows=_side_row(
                        old_number=old_number,
                        old_line=old_line,
                        new_number=new_number,
                        new_line=new_line,
                    )
                )
                remaining -= cost
                shown_rows += cost
        else:
            for offset, line in enumerate(old_lines):
                if remaining <= 0:
                    break

                if (
                    underline and offset < len(new_lines)
                    and (remaining_chars is None or remaining_chars > old_body_offset)
                ):
                    _underline_patch_edits(old_line=line, new_line=new_lines[offset])

                _emit_rows(
                    rows=_inline_row(number=hunk["old_start"] + offset, line=line, sign=prefix_del, fg=fg_del, bg=bg_del)
                )
                remaining -= 1
                shown_rows += 1

            for offset, line in enumerate(new_lines):
                if remaining <= 0:
                    break

                _emit_rows(
                    rows=_inline_row(number=hunk["new_start"] + offset, line=line, sign=prefix_add, fg=fg_add, bg=bg_add)
                )
                remaining -= 1
                shown_rows += 1

        for offset in range(len(after_lines)):
            _emit_rows(rows=_context_row(
                old_number=hunk["after_old_start"] + offset,
                new_number=hunk["after_new_start"] + offset,
                old_line=hunk["old_after_lines_styled"][offset],
                new_line=hunk["new_after_lines_styled"][offset],
            ))

    rest_rows = max(0, total_rows - shown_rows)

    if rest_rows:
        out.append(HiddenLines(count=rest_rows))

    return out


def _show_tool_compact(
    call: ToolCall | None,
    result: ToolResult | None,
    cmd: str,
    tool_name: str,
    args: dict,
    *,
    skipped: bool = False,
    lead_frame: str = "",
) -> None:
    """Render one compact tool-result block"""
    raw_args = args
    args = prepare_display_args(
        args=args,
        expanded=is_block_expanded(block_name=tool_name),
        head=compact_head_lines(),
        tail=compact_tail_lines(),
    )

    is_ok = True
    icon = ""
    status_color = t(role="success")

    if skipped:
        icon = ui_for_render().get(path="symbols.stopped") + " skipped (interrupted)"
        status_color = t(role="warning")
    elif result is not None and result.output.startswith("[permission denied]"):
        is_ok = False
        icon = _i18n(key="tool.permission_denied")
        status_color = t(role="warning")
    elif result is not None:
        is_ok = result.status == "ok"

        if is_ok:
            icon = ui_for_render().get(path="symbols.done")
        elif result.exit_code == -1:
            icon = ui_for_render().get(path="symbols.error")
        else:
            icon = f"{ui_for_render().get(path='symbols.error')} exit {result.exit_code}"

        if is_ok:
            status_color = t(role="success")
        else:
            status_color = t(role="error")

    if result is not None:
        elapsed = result.elapsed or 0.0
    else:
        elapsed = 0.0

    ui, token_counter = _render_dependencies()
    time_str = _renderer_format_elapsed(elapsed=elapsed, localization=ui.localization)

    if skipped:
        status_full = icon
    elif icon:
        status_full = (
            f"{icon}{time_str}"
            f"{_renderer_format_tokens(call=call, result=result, token_counter=token_counter, ui=ui)}"
        )
    else:
        status_full = ""

    parts: list = [
        _compact_title_text(
            tool_name=tool_name,
            args=args,
            workdir=get_working_dir(),
            display_metadata=tool_display,
            format_path=lambda *, path, workdir: _format_path_for_title(
                path=path,
                workdir=workdir,
                pluralize=lambda *, count, singular, plural: _plural(
                    count, singular, plural
                ),
            ),
            title_arg=tool_title_arg,
            expanded=is_block_expanded,
            link_style=lambda raw_path, base_color: _renderer_file_link_style(
                raw_path=raw_path, base_color=base_color, resolve_path=resolve_path
            ),
            status_icon=status_full,
            status_color=status_color,
            lead_frame=lead_frame,
            ui=ui,
        ),
    ]

    preview = None

    if result is None or result.status == "ok" or tool_name == "patch_file":
        preview = _compact_preview_content(
            tool_name=tool_name,
            args=raw_args,
            result=result,
        )

    if preview:
        parts.extend(preview)
    else:
        summary = _compact_summary_line(
            tool_name=tool_name,
            args=args,
            result=result,
            cmd=cmd,
            workdir=get_working_dir(),
            relative_path=_relative_display_path,
            ui=ui, token_counter=token_counter,
        )

        if summary:
            if result is not None and result.status != "ok":
                sum_color = t(role="error")
            else:
                sum_color = t(role="info")

            lines = summary.split("\n")
            prefix = _render_summary_prefix()

            for line in lines:
                rendered = Text(f"{prefix}{line}", style=sum_color)

                if "ctrl+o" in line.lower():
                    # Match the first visible count in an expandable summary row
                    count_match = re.search(r"\d+", line)

                    if count_match:
                        start = len(prefix) + count_match.start()
                        rendered.stylize(
                            f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                            start,
                            start + len(count_match.group(0)),
                        )

                parts.append(rendered)

    if not is_block_expanded(block_name=tool_name):
        parts[1:] = limit_tool_output(
            rows=parts[1:],
            max_chars=int(ui_for_render().get(path="limits.compact_preview_chars")),
            console=console,
        )

    print_block(renderable=Group(*parts))


def show_tool_combined(
    call: ToolCall,
    result: ToolResult,
    subtitle: str = "",
    *,
    lead_frame: str = "",
):
    """Render one panel with command arguments above its result output"""
    if call.tool_name == "plan":
        return

    tool_name = call.tool_name
    args = call.args
    cmd = call.command.strip()

    _store_tool(call=call, result=result, subtitle=subtitle)
    _show_tool_compact(
        call=call,
        result=result,
        cmd=cmd,
        tool_name=tool_name,
        args=args,
        lead_frame=lead_frame,
    )


def render_scan_combined(pairs: list[tuple[ToolCall, ToolResult]]) -> Group:
    """Build a compact block for completed read and grep results"""
    n = len(pairs)
    names = {call.tool_name for call, _ in pairs}
    all_ok = all(r.status == "ok" for _, r in pairs)

    if all_ok:
        icon = ui_for_render().get(path="symbols.done")
        status_color = t(role="success")
    else:
        icon = ui_for_render().get(path="symbols.error")
        status_color = t(role="error")

    total_elapsed = sum((r.elapsed or 0.0) for _, r in pairs)
    ui, token_counter = _render_dependencies()
    time_str = _renderer_format_elapsed(elapsed=total_elapsed, localization=ui.localization)

    total_tk = sum(token_counter.count(text=r.output) for _, r in pairs)

    info_items: list[tuple[str, str]] = []

    for call, result in pairs:
        if call.tool_name == "grep":
            item = _format_grep_info(call=call, result=result)
        else:
            item = _format_read_info(call=call, result=result)

        if item is not None:
            path, suffix = item
        else:
            path, suffix = call.args.get("path", ""), "read"

        info_items.append((path, suffix))

    if "read" in names:
        synthetic_name = "read"
    else:
        synthetic_name = "grep"

    status_text = f"{icon}{time_str} {ui_for_render().get(path='symbols.input_tokens')}{format_tokens(n=total_tk)}"

    if names == {"read"}:
        parts: list = [
            _compact_title_text(
                tool_name="read",
                args={"_combined_read_count": n},
                workdir=get_working_dir(),
                display_metadata=tool_display,
                format_path=lambda *, path, workdir: _format_path_for_title(
                    path=path,
                    workdir=workdir,
                    pluralize=lambda *, count, singular, plural: _plural(
                        count, singular, plural
                    ),
                ),
                title_arg=tool_title_arg,
                expanded=is_block_expanded,
                link_style=lambda raw_path, base_color: _renderer_file_link_style(
                    raw_path=raw_path, base_color=base_color, resolve_path=resolve_path
                ),
                status_icon=status_text,
                status_color=status_color,
                ui=ui,
            )
        ]
    else:
        read_disp, read_color = tool_display(tool_name="read")
        grep_disp, grep_color = tool_display(tool_name="grep")

        if "read" in names:
            display, color = f"{read_disp} + {grep_disp}", read_color
        else:
            display, color = grep_disp, grep_color

        title = Text()
        title.append(display, style=f"{ui_for_render().get(path='styles.strong')} {color}")
        title.append("  ")
        title.append(status_text, style=status_color)
        parts = [title]

    if not info_items:
        return Group(*parts)

    summary_prefix = _render_summary_prefix()

    if is_block_expanded(block_name=synthetic_name):
        continuation = " " * visible_width(s=summary_prefix)

        for i, (path, suffix) in enumerate(info_items):
            if i == 0:
                prefix = summary_prefix
            else:
                prefix = continuation

            line = Text()
            line.append(prefix, style=t(role="info"))
            line.append(
                _relative_display_path(path=path, workdir=get_working_dir()),
                style=_renderer_file_link_style(raw_path=path, base_color="info", resolve_path=resolve_path),
            )
            if call.tool_name == "grep":
                line.append(f" {suffix}", style=t(role="info"))
            else:
                line.append(f"{ui_for_render().get(path='symbols.separator')}{suffix}", style=t(role="info"))

            parts.append(line)
    else:
        if names == {"read"}:
            count_key = "compact.files_n"
        else:
            count_key = "compact.scans_n"

        parts.append(
            styled_count_text(
                message=_i18n(key=count_key, n=n),
                n=n,
                prefix=summary_prefix,
                base_style=t(role="dim_text"),
                number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
            )
        )

    return Group(*parts)


def show_scan_combined(pairs: list[tuple[ToolCall, ToolResult]]) -> None:
    """Render and persist adjacent read and grep results as one compact block"""
    if not pairs:
        return

    _store_scan_group(pairs=pairs)
    print_block(renderable=render_scan_combined(pairs=pairs))


def _format_grep_info(call: ToolCall, result: ToolResult) -> tuple[str, str]:
    """Return path and summary metadata for one combined grep result"""
    args = call.args
    path = str(args.get("path") or ".")
    pattern = str(args.get("pattern") or args.get("include") or "").strip()
    first = result.output.strip().split("\n", 1)[0].rstrip(":")
    suffix_parts = []

    if pattern:
        suffix_parts.append(f"/{pattern[:30]}/")

    if first:
        suffix_parts.append(first[:80])

    return path, " ".join(suffix_parts) or "grep"


def _format_read_info(call: ToolCall, result: ToolResult) -> tuple[str, str] | None:
    """Return path and summary metadata for one partial read result"""
    out = (result.output or "").strip()

    if not out:
        return None

    first = out.split("\n", 1)[0].strip()

    if not first.startswith("[") or not first.endswith("]"):
        return None

    info = first[1:-1]

    if not info:
        return None

    path = call.args.get("path", "")

    if "directory" in info:
        return (path, "directory")

    is_partial = False

    if "showing first" in info:
        is_partial = True
    elif "lines " in info and " of " in info:
        # Match the partial-read line-range metadata
        m = re.search(r"lines (\d+)-(\d+) of (\d+)", info)

        if m:
            start, end, total = int(m.group(1)), int(m.group(2)), int(m.group(3))

            if not (start == 1 and end == total):
                is_partial = True

    if not is_partial:
        return None

    suffix = info

    li = info.find("lines")

    if li >= 0:
        suffix = info[li:].strip()
    else:
        separator = ui_for_render().get(path="symbols.separator").strip()

        if separator and separator in info:
            suffix = info.rsplit(separator, 1)[-1].strip()

    return (path, suffix)


def render_md_panel(text: str, subtitle: str = "", message_num: int = 0):
    """Render and store one assistant Markdown response"""
    _store_assistant(text=text, subtitle=subtitle, message_num=message_num)
    text = latex_to_unicode(text=text, convert_fragment=latex_converter_for_render(), markdown=True)
    md = ResponseMarkdown(
        escape_md_underscores(text=text)
    )

    stripped = text.lstrip("\n").rstrip()
    first_nl = stripped.find("\n")

    if first_nl < 0:
        first_line = stripped
        rest = ""
    else:
        first_line = stripped[:first_nl]
        rest = stripped[first_nl + 1 :].lstrip("\n")

    is_block = is_markdown_block(first_line=first_line, rest=rest)
    header = Text()
    header.append(ui_for_render().get(path="symbols.active") + " ", style=f"{ui_for_render().get(path='styles.strong')} {t(role='success')}")

    if first_line and not is_block:
        header.append_text(inline_md(text=first_line))

        if not rest:
            return header

        rest_md = ResponseMarkdown(
            escape_md_underscores(text=rest),
        )
        return Group(header, rest_md)

    return Group(header, md)
