import re
import textwrap

from rich.console import Group
from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.cli.ui.agent import plan_view
from necli.interfaces.cli.ui.agent.projection_context import get_cli_projection, latex_converter_for_render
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
from necli.interfaces.cli.ui.configuration.legacy_read import is_block_full_for_render as is_block_full
from necli.interfaces.cli.ui.configuration.i18n import plural as _plural
from necli.interfaces.cli.ui.configuration.i18n import t as _i18n
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from necli.interfaces.cli.ui.formatting import escape_md_underscores, format_tokens, latex_to_unicode
from necli.interfaces.cli.ui.syntax import EXT_LEXER_MAP, highlight_lines
from necli.interfaces.cli.ui.text_layout import visible_width
from necli.interfaces.cli.ui.text_styles import styled_count_text
from necli.interfaces.cli.ui.agent.renderer_primitives import (
    create_background_row as _create_background_row,
    wrap_styled_text as _wrap_styled_text,
)
from necli.interfaces.cli.ui.agent.tool_read_model import (
    format_path_for_title as _format_path_for_title,
    prepare_display_args,
    relative_display_path as _relative_display_path,
    tool_title_arg,
)
from necli.interfaces.cli.ui.agent.tool_renderer import (
    compact_summary_line as _compact_summary_line,
    compact_title_text as _compact_title_text,
    file_link_style as _renderer_file_link_style,
    format_elapsed as _renderer_format_elapsed,
    format_tool_tokens as _renderer_format_tokens,
    tasks_preview,
)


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


def _compact_preview_content(
    tool_name: str, args: dict, result: ToolResult | None
) -> list | None:
    """Build rich compact-preview rows for a completed tool call"""
    if tool_name == "subagent" and args.get("phases"):
        rows = []
        phases = args["phases"]

        for index, phase in enumerate(iterable=phases, start=1):
            scout = sum(task.get("role", "implement") == "scout" for task in phase["tasks"])
            implement = len(phase["tasks"]) - scout
            verify = sum(
                task.get("role", "implement") != "scout" and task.get("check", False)
                for task in phase["tasks"]
            )

            if index == len(phases):
                branch = "└"
            else:
                branch = "├"

            name = phase.get("name", f"Phase {index}").strip()
            separator = ui_for_render().get(path="symbols.separator")
            rows.append(
                Text(
                    f"  {branch} {name}{separator}{scout}⌕"
                    f"{separator}{implement}⚒{separator}{verify}✓",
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

        out.append(
            Text(
                f"  {ui_for_render().get(path='symbols.summary_prefix').rstrip()} {_i18n(key='compact.lines_n', n=n)}",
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

        for i, code in enumerate(highlight_lines(lines=lines, lexer=lexer)[:len(head)], start=1):
            num = Text(f"      {str(i).rjust(num_w)} ", style=t(role="fg_primary"))

            code_width = max(1, console.width - visible_width(s=num.plain))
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
                    )
                )

        if total > len(head):
            rest = total - len(head)
            out.append(
                styled_count_text(
                    message=_i18n(key="compact.more_lines", n=rest),
                    n=rest,
                    prefix="        ",
                    base_style=f"{ui_for_render().get(path='styles.emphasis')} {t(role='dim_text')}",
                    number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                )
            )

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

        num_w = len(str(total))
        out: list = []

        if offset > 0:
            out.append(
                styled_count_text(
                    message=_i18n(key="compact.more_lines", n=offset),
                    n=offset,
                    prefix="        ",
                    base_style=ui_for_render().get(path="styles.thought"),
                    number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                )
            )

        summary_prefix = f"  {ui_for_render().get(path='symbols.summary_prefix').rstrip()} "

        for i, ln in enumerate(head, start=offset + 1):
            if i == offset + 1 and offset == 0:
                num = Text(
                    text=f"{summary_prefix}{str(i).rjust(num_w)} ",
                    style=t(role="fg_primary"),
                )
            else:
                num = Text(f"{' ' * visible_width(s=summary_prefix)}{str(i).rjust(num_w)} ", style=t(role="fg_primary"))

            out.append(num + Text(ln))

        if offset == 0 and total > len(head):
            rest = total - len(head)
            out.append(
                styled_count_text(
                    message=_i18n(key="compact.more_lines", n=rest),
                    n=rest,
                    prefix="        ",
                    base_style=ui_for_render().get(path="styles.thought"),
                    number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                )
            )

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

        indent = "  "

        if not is_block_expanded(block_name=tool_name):
            return [
                styled_count_text(
                    message=_i18n(key="compact.queries_n", n=len(queries)),
                    n=len(queries),
                    prefix=f"{indent}{ui_for_render().get(path='symbols.summary_prefix').rstrip()} ",
                    base_style=t(role="dim_text"),
                    number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                )
            ]

        out: list = []

        for i, query in enumerate(queries):
            if i == 0:
                prefix = ui_for_render().get(path="symbols.summary_prefix").rstrip() + " "
            else:
                prefix = "  "

            out.append(Text(f"{indent}{prefix}{query}", style=t(role="info")))

        return out

    if tool_name == "memory" and result is not None and result.status == "ok":
        if args.get("action") == "list":
            return _compact_memory_catalog_preview(result=result)

        return _compact_memory_preview(result=result)

    if tool_name == "read" and result is not None:
        out = _compact_read_preview(result=result, args=args)

        if out is not None:
            return out

    return None


def _compact_read_preview(result: ToolResult, args: dict | None = None) -> list | None:
    """Build the expanded preview for one or more read results"""
    if not is_block_expanded(block_name="read"):
        return None

    output = (result.output or "").strip()

    if not output:
        return None

    lines = output.split("\n")

    if args and args.get("path") and not args.get("_combined_read_count"):
        path = str(args["path"])
        suffix = ""
        requested_lines = args.get("lines")

        if requested_lines:
            first = lines[0].strip()

            if first.startswith("[") and first.endswith("]"):
                info = first[1:-1]
            else:
                info = ""

            marker = info.find("lines ")

            if marker >= 0:
                suffix = info[marker:].strip()
            else:
                suffix = str(requested_lines)

        line = Text(f"  {ui_for_render().get(path='symbols.summary_prefix').rstrip()} ", style=t(role="info"))
        line.append(
            _relative_display_path(path=path, workdir=get_working_dir()),
            style=_renderer_file_link_style(raw_path=path, base_color="info", resolve_path=resolve_path),
        )

        if suffix:
            line.append(f"{ui_for_render().get(path='symbols.separator')}{suffix}", style=t(role="info"))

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
    indent = "  "

    for i, txt in enumerate(info_texts):
        if i == 0:
            prefix = ui_for_render().get(path="symbols.summary_prefix").rstrip() + " "
        else:
            prefix = "  "

        sep = txt.rfind("·")

        if sep >= 0:
            path_part = txt[:sep].strip()
            suffix_part = txt[sep + 1 :].strip()
        else:
            path_part = txt
            suffix_part = ""

        line = Text()
        line.append(f"{indent}{prefix}", style=t(role="info"))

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


def _compact_memory_preview(result: ToolResult) -> list | None:
    """Build a compact preview for one memory operation"""
    output = (result.output or "").rstrip("\n")

    if not output:
        return None

    # Match and remove the leading memory path header
    rest = re.sub(r"^=== path: .+? ===\s*", "", output).strip()

    # Match the leading bracketed memory metadata row
    meta_match = re.match(r"^\[(.+?)\]\s*\n?", rest)
    body = rest
    meta_parts = []

    if meta_match:
        meta_str = meta_match.group(1)
        body = rest[meta_match.end() :].strip()

        for kv in meta_str.split(","):
            kv = kv.strip()

            if is_block_expanded(block_name="memory") or kv.startswith(("scope=", "type=")):
                meta_parts.append(kv)

    out: list = []

    if meta_parts:
        out.append(
            Text(
                f"  {ui_for_render().get(path='symbols.summary_prefix').rstrip()} {', '.join(meta_parts)}",
                style=t(role="info"),
            )
        )

    if body:
        body_lines = body.split("\n")
    else:
        body_lines = []

    if is_block_expanded(block_name="memory"):
        limit = None
    else:
        limit = 5

    if limit is None:
        head = body_lines
    else:
        head = body_lines[:limit]

    out.extend(Text(f"      {ln}", style=t(role="dim_text")) for ln in head)

    if limit is not None and len(body_lines) > limit:
        rest_n = len(body_lines) - limit
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=rest_n),
                n=rest_n,
                prefix="      ",
                base_style=f"{ui_for_render().get(path='styles.emphasis')} {t(role='dim_text')}",
                number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
            )
        )

    return out or None


def _compact_memory_catalog_preview(result: ToolResult) -> list | None:
    """Build a compact preview for the memory catalog"""
    output = (result.output or "").rstrip("\n")

    if not output:
        return None

    rows = [line for line in output.split("\n") if line.strip()]

    if is_block_expanded(block_name="memory"):
        limit = None
    else:
        limit = 2

    if limit is None:
        head = rows
    else:
        head = rows[:limit]

    out = []

    for i, line in enumerate(head):
        if i == 0:
            prefix = ui_for_render().get(path="symbols.summary_prefix").rstrip() + " "
            style = t(role="info")
        else:
            prefix = "   "
            style = t(role="dim_text")

        out.append(
            Text(
                f"  {prefix}{line}",
                style=style,
            )
        )

    if limit is not None and len(rows) > limit:
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=len(rows) - limit),
                n=len(rows) - limit,
                prefix="      ",
                base_style=f"{ui_for_render().get(path='styles.emphasis')} {t(role='dim_text')}",
                number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
            )
        )

    return out


def _compact_patch_preview(args: dict, result: ToolResult) -> list:
    """Build a patch_file diff preview that preserves each applied hunk as a unit"""
    out: list = []

    summary = ""

    for line in (result.output or "").split("\n"):
        stripped = line.strip()

        if stripped.startswith("✓"):
            summary = stripped.lstrip("✓").strip()
            break

    if summary:
        # Match the parenthesized patch statistics in the success summary
        m = re.match(r"^.*?\s+updated\s+\((.+)\)\s*$", summary)

        if m:
            stats = m.group(1)
            parts = []

            for chunk in stats.split(","):
                chunk = chunk.strip()
                # Match the changed-row statistic emitted as "N changed"
                changed = re.match(r"^(\d+)\s+changed$", chunk)
                # Match the added-row statistic emitted as "+N added"
                added = re.match(r"^\+(\d+)\s+added$", chunk)
                # Match the removed-row statistic emitted as "-N removed"
                removed = re.match(r"^-(\d+)\s+removed$", chunk)

                if changed:
                    parts.append(_i18n(key="patch.stats_changed", n=int(changed.group(1))))
                elif added:
                    parts.append(_i18n(key="patch.stats_added", n=int(added.group(1))))
                elif removed:
                    parts.append(_i18n(key="patch.stats_removed", n=int(removed.group(1))))
                else:
                    parts.append(chunk)

            if parts:
                summary = ", ".join(parts)
            else:
                summary = stats

        out.append(
            Text(
                f"  {ui_for_render().get(path='symbols.summary_prefix').rstrip()} {summary}",
                style=t(role="warning"),
            )
        )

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

    if is_block_expanded(block_name="patch_file"):
        limit = None
    else:
        limit = _preview_limit()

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

    def _inline_row(number: int, line: Text, sign: str, fg: str, bg: str) -> list[Text]:
        """Build wrapped inline diff rows"""
        prefix = Text(f"      {str(number).rjust(num_w)} ", style=t(role="fg_primary"))
        sign_text = Text(sign, style=f"{ui_for_render().get(path='styles.strong')} {fg} on {bg}")
        body_width = max(
            8,
            console.width - visible_width(s=prefix.plain) - visible_width(s=sign) - 2,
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
    side_fixed = 6 + num_w + 1 + len(prefix_del) + 6 + num_w + 1 + len(prefix_add) + len(separator)
    side_cell_width = max(8, (console.width - side_fixed) // 2)
    side_separator_column = 6 + num_w + 1 + len(prefix_del) + side_cell_width + len(separator) // 2

    def _side_row(
        old_number: int | None,
        old_line: Text | None,
        new_number: int | None,
        new_line: Text | None,
        unchanged: bool = False,
    ) -> list[Text]:
        """Build wrapped side-by-side diff or context rows"""
        cell_width = side_cell_width

        if unchanged:
            old_sign = " " * len(prefix_del)
            new_sign = " " * len(prefix_add)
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
                _wrap_styled_text(text=old_line.copy(), width=cell_width, console=console)
            )

        if new_number is None:
            new_bodies: list[Text | None] = [None]
        else:
            new_bodies = list(
                _wrap_styled_text(text=new_line.copy(), width=cell_width, console=console)
            )

        rows = []

        for index in range(max(len(old_bodies), len(new_bodies))):
            row = Text()

            if index >= len(old_bodies) or old_bodies[index] is None:
                row.append(" " * (6 + num_w + 1 + len(prefix_del) + cell_width))
            else:
                if index == 0:
                    row.append(
                        f"      {str(old_number).rjust(num_w)} ",
                        style=t(role="fg_primary"),
                    )
                    row.append(old_sign, style=old_style)
                else:
                    row.append(" " * (6 + num_w + 1))
                    row.append(" " * len(prefix_del), style=old_background)

                old_body = old_bodies[index]
                old_body.stylize(old_background)

                if visible_width(s=old_body.plain) < cell_width:
                    old_body.append(
                        " " * (cell_width - visible_width(s=old_body.plain)),
                        style=old_background,
                    )

                row.append_text(old_body)

            row.append(separator, style=ui_for_render().get(path="styles.secondary"))

            if index >= len(new_bodies) or new_bodies[index] is None:
                row.append(" " * (num_w + 1 + len(prefix_add) + cell_width))
            else:
                if index == 0:
                    row.append(
                        f"{str(new_number).rjust(num_w)} ",
                        style=t(role="fg_primary"),
                    )
                    row.append(new_sign, style=new_style)
                else:
                    row.append(" " * (num_w + 1))
                    row.append(" " * len(prefix_add), style=new_background)

                new_body = new_bodies[index]
                new_body.stylize(new_background)

                if visible_width(s=new_body.plain) < cell_width:
                    new_body.append(
                        " " * (cell_width - visible_width(s=new_body.plain)),
                        style=new_background,
                    )

                row.append_text(new_body)

            rows.append(row)

        return rows

    def _context_row(old_number: int, new_number: int, old_line: Text, new_line: Text) -> list[Text]:
        """Build wrapped unchanged context using the active diff layout"""
        if mode == "side_by_side" and console.width >= 72:
            return _side_row(
                old_number=old_number,
                old_line=old_line,
                new_number=new_number,
                new_line=new_line,
                unchanged=True,
            )

        prefix = Text(
            f"      {str(new_number).rjust(num_w)} {' ' * len(prefix_add)}",
            style=t(role="fg_primary"),
        )
        body_width = max(8, console.width - visible_width(s=prefix.plain) - 2)
        rows = []

        for index, body in enumerate(
            _wrap_styled_text(text=new_line.copy(), width=body_width, console=console)
        ):
            if index == 0:
                rows.append(prefix + body)
            else:
                rows.append(Text(" " * visible_width(s=prefix.plain)) + body)

        return rows

    shown_rows = 0
    rendered_hunks = 0

    for _hunk_index, hunk in enumerate(hunks):
        old_lines = hunk["old_old_lines_styled"]
        new_lines = hunk["new_new_lines_styled"]
        before_lines = hunk["before_lines"]
        after_lines = hunk["after_lines"]

        if remaining <= 0 and not hunk["failed"]:
            continue

        if rendered_hunks and not hunk["connected"]:
            if mode == "side_by_side" and console.width >= 72:
                marker_offset = max(0, side_separator_column - len(hunk_separator) // 2)
                marker = (" " * marker_offset) + hunk_separator
            else:
                marker = f"      {' ' * num_w}   {hunk_separator}"

            out.append(Text(marker, style=t(role="dim_text")))

        rendered_hunks += 1

        if hunk["failed"]:
            out.append(
                Text(
                    f"      {_i18n(key='patch.find_not_found', index=hunk['patch_index'])}",
                    style=t(role="error"),
                )
            )
            continue

        for offset in range(len(before_lines)):
            out.extend(_context_row(
                old_number=hunk["before_start"] + offset,
                new_number=hunk["before_new_start"] + offset,
                old_line=hunk["old_before_lines_styled"][offset],
                new_line=hunk["new_before_lines_styled"][offset],
            ))

        if mode == "side_by_side" and console.width >= 72:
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

                out.extend(
                    _side_row(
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

                out.extend(
                    _inline_row(number=hunk["old_start"] + offset, line=line, sign=prefix_del, fg=fg_del, bg=bg_del)
                )
                remaining -= 1
                shown_rows += 1

            for offset, line in enumerate(new_lines):
                if remaining <= 0:
                    break

                out.extend(
                    _inline_row(number=hunk["new_start"] + offset, line=line, sign=prefix_add, fg=fg_add, bg=bg_add)
                )
                remaining -= 1
                shown_rows += 1

        for offset in range(len(after_lines)):
            out.extend(_context_row(
                old_number=hunk["after_old_start"] + offset,
                new_number=hunk["after_new_start"] + offset,
                old_line=hunk["old_after_lines_styled"][offset],
                new_line=hunk["new_after_lines_styled"][offset],
            ))

    rest_rows = max(0, total_rows - shown_rows)

    if rest_rows:
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=rest_rows),
                n=rest_rows,
                prefix="        ",
                base_style=f"{ui_for_render().get(path='styles.emphasis')} {t(role='dim_text')}",
                number_style=f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
            )
        )

    return out


def _show_tool_compact(
    call: ToolCall | None,
    result: ToolResult | None,
    cmd: str,
    tool_name: str,
    args: dict,
    *,
    skipped: bool = False,
) -> None:
    """Render one compact tool-result block"""
    raw_args = args
    # Memory file operations inject the result path into arguments for the title

    if tool_name == "memory" and result is not None:
        _out = result.output
        # Match the memory path header emitted by memory file operations
        _pm = re.search(r"^=== path: (.+?) ===\s*", _out)

        if _pm:
            raw_args = dict(raw_args)
            raw_args["path"] = _pm.group(1)

    args = prepare_display_args(
        args=raw_args,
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
            ui=ui,
        ),
    ]

    if result is None or result.status == "ok" or tool_name == "patch_file":
        preview = _compact_preview_content(
            tool_name=tool_name,
            args=raw_args,
            result=result,
        )

        if preview:
            parts.extend(preview)
            print_block(renderable=Group(*parts))
            return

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
        indent = "  "
        prefix = ui_for_render().get(path="symbols.summary_prefix").rstrip() + " "

        for line in lines:
            rendered = Text(f"{indent}{prefix}{line}", style=sum_color)

            if "ctrl+o" in line.lower():
                # Match the first visible count in an expandable summary row
                count_match = re.search(r"\d+", line)

                if count_match:
                    start = len(indent) + len(prefix) + count_match.start()
                    rendered.stylize(
                        f"{ui_for_render().get(path='styles.strong')} {t(role='info')}",
                        start,
                        start + len(count_match.group(0)),
                    )

            parts.append(rendered)

    print_block(renderable=Group(*parts))


def show_tool_combined(
    call: ToolCall,
    result: ToolResult,
    subtitle: str = "",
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

    if is_block_expanded(block_name=synthetic_name):
        indent = "  "

        for i, (path, suffix) in enumerate(info_items):
            if i == 0:
                prefix = ui_for_render().get(path="symbols.summary_prefix").rstrip() + " "
            else:
                prefix = "  "

            line = Text()
            line.append(f"{indent}{prefix}", style=t(role="info"))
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
        indent = "  "

        if names == {"read"}:
            count_key = "compact.files_n"
        else:
            count_key = "compact.scans_n"

        parts.append(
            styled_count_text(
                message=_i18n(key=count_key, n=n),
                n=n,
                prefix=f"{indent}{ui_for_render().get(path='symbols.summary_prefix').rstrip()} ",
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
    text = latex_to_unicode(text=text, convert_fragment=latex_converter_for_render())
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
        header.append(Text.from_markup(inline_md(text=first_line)))

        if not rest:
            return header

        rest_md = ResponseMarkdown(
            escape_md_underscores(text=rest),
        )
        return Group(header, rest_md)

    return Group(header, md)
