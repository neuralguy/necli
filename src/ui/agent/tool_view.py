"""Render tool commands, results, previews, and assistant response panels

Constants:
    _STATIC_CAPTURE - Redirects static rendering into a replay console when active
    _REPLAY_ACTIVE - Prevents replay rendering from writing duplicate store entries
    _EXPANDED_PREVIEW - Stores whether compact previews are globally expanded

Objects:
    console - Renders tool output when no interactive shell owns the terminal
    _console_printed_any - Tracks whether headless static output already has content

Functions:
    _normalize_grapheme_styles - Applies one Rich style to each complete grapheme cluster
    _create_background_row - Builds one fixed-width create-file row without Rich text cropping
    _wrap_styled_text - Wraps styled text without discarding content
    set_static_capture - Sets the console used to capture static replay output
    get_static_capture - Returns the active static replay capture console
    print_block - Writes one top-level render block with consistent vertical spacing
    print_static - Writes one renderable through the shell or headless console
    set_replay_active - Enables or disables replay storage suppression
    _render_store - Returns the current render store when storage is enabled
    _store_tool - Stores one completed or incomplete tool render event
    _store_scan_group - Stores one combined read and grep render event
    _store_command - Stores one tool command without a result
    _store_assistant - Stores one assistant response block
    show_plan_update - Renders and stores one plan update
    compact_head_lines - Returns the configured compact preview head length
    compact_tail_lines - Returns the configured compact preview tail length
    spinner_frames - Returns the configured spinner animation frames
    _resolve_color - Resolves a direct or role-based display color
    _tool_display_entry - Resolves configured display metadata for a built-in tool
    _mcp_display_for - Resolves display metadata for an MCP tool
    tool_display - Returns display metadata for one tool with a caller-provided fallback
    tool_title_arg - Returns the argument used as the compact title for one tool
    _w - Returns the active bounded render width
    _compact_content - Collapses large text to configured head and tail sections
    _relative_display_path - Shortens project-contained absolute paths for display
    _format_path_for_title - Formats one path or path collection for a compact title
    _compact_display_value - Compacts a text argument for display
    prepare_display_args - Normalizes tool arguments for terminal presentation
    show_command - Renders and stores one tool command
    _file_link_style - Builds Rich link styling for one filesystem path
    _format_elapsed - Formats a tool duration for compact display
    _format_tool_tokens - Formats aggregate tool-result token usage
    _compact_title_text - Builds the title line for a compact tool block
    _compact_summary_line - Builds the summary line for a compact tool result
    is_block_expanded - Reports whether one result block is currently expanded
    set_expanded_preview - Sets global compact-preview expansion state
    is_expanded_preview - Reports global compact-preview expansion state
    _preview_limit - Returns the active preview row limit
    _compact_preview_content - Builds a compact generic result preview
    _compact_read_preview - Builds a compact file-read preview
    _compact_result_list_preview - Builds a compact list-result preview
    _compact_memory_preview - Builds a compact memory-result preview
    _compact_memory_catalog_preview - Builds a compact memory catalog preview
    _compact_patch_preview - Builds a compact patch preview
    _show_tool_compact - Renders one compact tool-result block
    show_tool_combined - Renders and stores one completed tool result
    show_scan_combined - Renders combined read and grep results
    _format_grep_info - Formats compact grep-result metadata
    _format_read_info - Formats compact read-result metadata
    render_md_panel - Renders one assistant Markdown response panel
"""

import asyncio
import json
import os
import re
import textwrap

from rich.console import Console, Group
from rich.segment import Segment, Segments
from rich.syntax import Syntax
from rich.text import Text
from wcwidth import iter_graphemes

import tools
from agent.context import get_current_context
from agent.planner import Plan, plan_to_snapshot, render_plan_panel
from agent.workspace import get_working_dir, resolve_path
from config.display import is_block_full
from config.i18n import format_duration, plural
from config.i18n import t as _i18n
from config.logger import logger
from config.themes import t
from config.ui import ui
from session.tokens import count_tokens
from ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from ui.formatting import escape_md_underscores, format_tokens, latex_to_unicode
from ui.shell import get_shell
from ui.syntax import EXT_LEXER_MAP
from ui.text_layout import clip_visible, visible_width
from ui.text_styles import styled_count_text


def _normalize_grapheme_styles(text: Text) -> Text:
    """Apply one Rich style to each complete grapheme cluster"""
    normalized = Text()
    position = 0

    for grapheme in iter_graphemes(text.plain):
        normalized.append(
            grapheme,
            style=text.get_style_at_offset(console=console, offset=position),
        )
        position += len(grapheme)

    return normalized


def _create_background_row(prefix: Text, text: Text, width: int) -> Segments:
    """Build one create-file row whose background reaches the terminal edge"""
    text = _normalize_grapheme_styles(text=text)
    text.stylize("on #25272b")
    return Segments(
        [
            *prefix.render(console=console),
            *text.render(console=console),
            Segment("\x1b[48;2;37;39;43m\x1b[0K\x1b[0m", control=()),
            Segment.line(),
        ]
    )


def _wrap_styled_text(text: Text, *, width: int) -> list[Text]:
    """Wrap styled text without discarding content"""
    return list(
        text.wrap(
            console=console,
            width=max(1, width),
            overflow="fold",
            no_wrap=False,
        )
    )


console = Console()

_STATIC_CAPTURE: Console | None = None


def set_static_capture(target: Console | None) -> None:
    """Set the console used to capture static replay output"""
    global _STATIC_CAPTURE
    _STATIC_CAPTURE = target


def get_static_capture() -> Console | None:
    """Return the active static replay capture console"""
    return _STATIC_CAPTURE


_console_printed_any = False


def print_block(renderable) -> None:
    """Write one top-level render block with consistent vertical spacing"""
    global _console_printed_any

    if _STATIC_CAPTURE is not None:
        print_static(renderable=renderable)
        return

    shell = get_shell()

    if shell is not None:
        if not shell.static_tail_blank():
            renderable = Group(Text(""), renderable)
    elif _console_printed_any:
        renderable = Group(Text(""), renderable)

    _console_printed_any = True
    print_static(renderable=renderable)


def print_static(renderable) -> None:
    """Write one renderable through the shell or headless console"""
    target = _STATIC_CAPTURE

    if target is not None:
        target.print(renderable)
        return

    shell = get_shell()

    if shell is None:
        console.print(renderable)
        return

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(getattr(shell, "app", None), "loop", None)

        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(shell.print_static, renderable)
                return
            except RuntimeError as error:
                logger.debug(f"static output scheduling failed: {error}")

    shell.print_static(renderable=renderable)


_REPLAY_ACTIVE = False


def set_replay_active(active: bool) -> None:
    """Enable or disable replay storage suppression"""
    global _REPLAY_ACTIVE
    _REPLAY_ACTIVE = bool(active)


def _render_store():
    """Return the current render store when storage is enabled"""
    if _REPLAY_ACTIVE:
        return None

    ctx = get_current_context()

    if ctx is None:
        return None

    return ctx.render_store


def _store_tool(call, result, subtitle: str = "") -> None:
    """Store one completed or incomplete tool render event"""
    store = _render_store()

    if store is None:
        return

    if result is None:
        store.add_command_only(call=call, subtitle=subtitle)
    else:
        store.add_tool(call=call, result=result, subtitle=subtitle)


def _store_scan_group(pairs: list[tuple[tools.ToolCall, tools.ToolResult]]) -> None:
    """Store one combined read and grep render event"""
    store = _render_store()

    if store is None:
        return

    store.add_scan_group(pairs=pairs)


def _store_command(cmd: str, tool_name: str, args: dict, subtitle: str = "") -> None:
    """Store one tool command without a result"""
    store = _render_store()

    if store is None:
        return

    call = tools.ToolCall(command=cmd, tool_name=tool_name, args=dict(args))
    store.add_command_only(call=call, subtitle=subtitle)


def _store_assistant(text: str, subtitle: str = "", message_num: int = 0) -> None:
    """Store one assistant response block"""
    store = _render_store()

    if store is None:
        return

    store.add_assistant_block(
        text=text,
        subtitle=subtitle,
        message_num=message_num,
    )


def show_plan_update(
    plan: Plan | None,
    action: str = "",
    focus_index: int | None = None,
) -> None:
    """Render and store one plan update"""
    if plan is None or not plan.steps:
        return

    if focus_index is None:
        focus_index = plan.current_step_index

    if focus_index is None:
        focus_index = 0

    print_block(renderable=render_plan_panel(plan=plan, focus_index=focus_index))

    if _REPLAY_ACTIVE:
        return

    ctx = get_current_context()

    if ctx is None:
        return

    ctx.render_store.add_plan(
        plan_snapshot=plan_to_snapshot(plan=plan),
        action=action,
        focus_index=focus_index,
    )


def compact_head_lines() -> int:
    """Return the configured compact preview head length"""
    return int(ui.get("limits.compact_head_lines", 10))


def compact_tail_lines() -> int:
    """Return the configured compact preview tail length"""
    return int(ui.get("limits.compact_tail_lines", 10))


def spinner_frames() -> list[str]:
    """Return the configured spinner animation frames"""
    frames = ui.get("spinner.frames", None)

    if isinstance(frames, list) and frames:
        return [str(f) for f in frames]

    return [
        "\u280b",
        "\u2819",
        "\u2839",
        "\u2838",
        "\u283c",
        "\u2834",
        "\u2826",
        "\u2827",
        "\u2807",
        "\u280f",
    ]


def _resolve_color(entry: dict, default_role: str) -> str:
    """Resolve a direct or role-based display color"""
    direct = entry.get("color")

    if isinstance(direct, str) and direct.strip():
        return direct.strip()

    role = entry.get("color_role", default_role) or default_role
    return t(role=role)


def _tool_display_entry(tool_name: str) -> tuple[str, str] | None:
    """Resolve configured display metadata for a built-in tool"""
    entry = ui.get(f"tools.{tool_name}", None)

    if not isinstance(entry, dict):
        return None

    emoji = entry.get("emoji", "")
    label = entry.get("label", tool_name) or tool_name
    display_name = f"{emoji} {label}".strip()
    return (display_name, _resolve_color(entry=entry, default_role="warning"))


def _mcp_display_for(tool_name: str) -> tuple[str, str] | None:
    """Resolve display metadata for an MCP tool"""
    if not tool_name.startswith("mcp__"):
        return None

    rest = tool_name[5:]

    if "__" not in rest:
        return None

    server, tname = rest.split("__", 1)
    info = ui.mcp_display(server, tname)
    emoji = info.get("emoji", "⌁") or "⌁"
    label = info.get("label", f"{server}.{tname}")
    return (
        f"{emoji} {label}".strip(),
        _resolve_color(entry=info, default_role="magenta"),
    )


def tool_display(
    tool_name: str,
    default: tuple[str, str],
) -> tuple[str, str]:
    """Return display metadata for one tool with a caller-provided fallback"""
    entry = _tool_display_entry(tool_name=tool_name)

    if entry is None:
        entry = _mcp_display_for(tool_name=tool_name)

    if entry is None:
        return default

    return entry


def tool_title_arg(tool_name: str) -> str | None:
    """Return the argument used as the compact title for one tool"""
    match tool_name:
        case "web_fetch":
            return "urls"
        case "web_search":
            return "queries"
        case "skill" | "memory":
            return "name"
        case "poll":
            return "question"
        case "subagent":
            return "prompt"
        case "expand_tool_result":
            return "id"
        case "read" | "docx" | "pptx":
            return "path"
        case _:
            return None


def _w() -> int:
    """Return the active bounded render width"""
    return min(int(ui.get("limits.max_width", 100)), console.width)


def _compact_content(text: str, head: int | None = None, tail: int | None = None) -> str:
    """Collapse large text to configured head and tail sections"""
    if head is None:
        head = compact_head_lines()

    if tail is None:
        tail = compact_tail_lines()

    lines = text.split("\n")
    total = len(lines)

    if total <= head + tail + 2:
        return text

    skipped = total - head - tail
    head_lines = lines[:head]
    tail_lines: list[str] = []

    if tail > 0:
        tail_lines = lines[-tail:]

    return "\n".join(head_lines) + f"\n\n… {skipped} lines\n\n" + "\n".join(tail_lines)


def _relative_display_path(path: str) -> str:
    """Shorten project-contained absolute paths for display"""
    if not path or not os.path.isabs(path):
        return path

    try:
        relative = os.path.relpath(path, get_working_dir())

        if relative != ".." and not relative.startswith(".." + os.sep):
            return relative

    except (OSError, ValueError) as error:
        logger.debug(f"relative display path failed for {path}: {error}")

    return path


def _format_path_for_title(path: object) -> str:
    """Format one path or path collection for a compact title"""
    if isinstance(path, (list, tuple)):
        names: list[str] = []

        for item in path:
            display_item = item

            if isinstance(item, dict):
                display_item = item.get("path", str(item))

            if display_item:
                names.append(_relative_display_path(path=str(display_item)))

        if not names:
            return ""

        if len(names) == 1:
            return names[0]

        return f"{len(names)} {plural(len(names), 'file', 'files')}"

    if isinstance(path, dict):
        path = path.get("path", str(path))

    if not path:
        return ""

    return _relative_display_path(path=str(path))


def _compact_display_value(value: str, block_name: str = "") -> str:
    """Compact a text argument for display"""
    if (block_name and is_block_expanded(block_name=block_name)) or (not block_name and _EXPANDED_PREVIEW):
        return value

    return _compact_content(
        text=value,
        head=compact_head_lines(),
        tail=compact_tail_lines(),
    )


def prepare_display_args(args: dict, tool_name: str) -> dict:
    """Normalize tool arguments for terminal presentation"""
    display_args = dict(args)

    if "b64" in display_args:
        display_args["b64"] = f"({len(display_args['b64'])} chars base64)"

    if "content" in display_args and isinstance(display_args["content"], str):
        display_args["content"] = _compact_display_value(
            value=display_args["content"],
            block_name=tool_name,
        )

    if "patches" in display_args and isinstance(display_args["patches"], list):
        compact_patches = []

        for p in display_args["patches"]:
            cp = dict(p)

            for key in ("find", "replace"):
                if key in cp and isinstance(cp[key], str):
                    cp[key] = textwrap.dedent(cp[key])
                    cp[key] = _compact_display_value(
                        value=cp[key],
                        block_name=tool_name,
                    )

            compact_patches.append(cp)

        display_args["patches"] = compact_patches

    return display_args


def show_command(
    cmd: str,
    tool_name: str = "shell",
    args: dict | None = None,
    subtitle: str = "",
    *,
    skipped: bool = False,
):
    """Render and store one tool command"""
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
        subtitle=subtitle,
        skipped=skipped or "skipped" in subtitle.lower(),
    )


def _file_link_style(raw_path: str, base_color: str) -> str:
    """Build Rich link styling for one filesystem path"""
    if not raw_path:
        return f"bold {base_color}"

    return f"bold underline {base_color} link {resolve_path(path=raw_path).resolve().as_uri()}"


def _format_elapsed(elapsed: float) -> str:
    """Format a tool duration for compact display"""
    if elapsed < 0.05:
        return ""

    return " " + format_duration(seconds=elapsed, decimal_seconds=True)


def _format_tool_tokens(call: tools.ToolCall | None, result: tools.ToolResult) -> str:
    """Format aggregate tool-result token usage"""
    read_tools = {
        "read",
        "grep",
        "lsp_references",
        "web_search",
        "web_fetch",
        "image_search",
        "skill",
    }
    write_tools = {"create_file", "patch_file"}
    tool_name = result.name
    args: dict = {}

    if call is not None:
        tool_name = call.tool_name
        args = call.args

    if tool_name == "memory":
        action = str(args.get("action", ""))

        if action in ("list", "read"):
            return f" ↑{format_tokens(n=count_tokens(text=result.output))}"

        payload = json.dumps(args, ensure_ascii=False, default=str)
        return f" ↓{format_tokens(n=count_tokens(text=payload))}"

    if tool_name in ("docx", "pptx"):
        action = str(args.get("action", "")).lower()

        if action == "inspect":
            return f" ↑{format_tokens(n=count_tokens(text=result.output))}"

        payload = json.dumps(args, ensure_ascii=False, default=str)
        return f" ↓{format_tokens(n=count_tokens(text=payload))}"

    if tool_name in read_tools:
        return f" ↑{format_tokens(n=count_tokens(text=result.output))}"

    if tool_name in write_tools:
        payload = json.dumps(args, ensure_ascii=False, default=str)
        return f" ↓{format_tokens(n=count_tokens(text=payload))}"

    payload = json.dumps(args, ensure_ascii=False, default=str)
    return (
        f" ↑{format_tokens(n=count_tokens(text=result.output))}"
        f" ↓{format_tokens(n=count_tokens(text=payload))}"
    )


def _compact_title_text(
    tool_name: str,
    args: dict,
    status_icon: str = "",
    status_color: str = "",
    lead_frame: str = "",
) -> Text:
    """Build the title line for a compact tool block"""
    display_name, color = tool_display(
        tool_name=tool_name,
        default=("● Tool", "yellow"),
    )
    is_background_shell = tool_name == "shell" and args.get("background") is True

    if is_background_shell:
        display_name = display_name.split(" ", 1)[-1]

    if tool_name in ("memory", "docx", "pptx"):
        action = str(args.get("action", "")).strip().title()

        if action:
            display_name = f"{display_name} {action}"

    if lead_frame:
        parts = display_name.split(" ", 1)
        label = display_name

        if len(parts) == 2:
            label = parts[1]

        display_name = f"{lead_frame} {label}"

    txt = Text()

    if is_background_shell:
        txt.append("⌛︎", style=t(role="dim_text"))

    raw_path = args.get("path", "")

    if not raw_path and tool_name == "read":
        paths = args.get("paths")

        if paths:
            if isinstance(paths, (list, tuple)):
                raw_path = paths
            else:
                raw_path = str(paths)

    path_disp = _format_path_for_title(path=raw_path)
    arg_disp = path_disp
    combined_read_count = args.get("_combined_read_count")

    if tool_name == "read" and combined_read_count:
        arg_disp = ""

        if is_block_expanded(block_name="read"):
            arg_disp = f"{combined_read_count} files"

    search_queries = args.get("queries")
    grouped_search = (
        tool_name == "web_search" and isinstance(search_queries, list) and len(search_queries) > 1
    )

    if grouped_search:
        arg_disp = ""

        if is_block_expanded(block_name="web_search"):
            arg_disp = f"{len(search_queries)} queries"

    if tool_name == "grep" and args.get("pattern"):
        pat = str(args["pattern"])[:60]
        arg_disp = pat

        if path_disp:
            arg_disp = f"{pat} -> {path_disp}"

    is_file_path = bool(path_disp) and tool_name != "grep"

    if not arg_disp and not grouped_search:
        title_arg_key = tool_title_arg(tool_name=tool_name)

        if title_arg_key:
            val = args.get(title_arg_key)

            if isinstance(val, list):
                items = [str(v)[:60] for v in val[:3]]
                arg_disp = ", ".join(items)

                if len(val) > 3:
                    arg_disp += ", …"
            elif val:
                arg_disp = str(val)[:120]

    if not arg_disp and tool_name == "shell":
        arg_disp = args.get("command", "")

    if arg_disp:
        txt.append(f"{display_name}(", style=f"bold {color}")
        link_path: str | None = None

        if is_file_path:
            if isinstance(raw_path, str):
                link_path = raw_path
            elif path_disp and isinstance(path_disp, str) and tool_name == "read":
                link_path = path_disp

        if link_path:
            txt.append(
                arg_disp,
                style=_file_link_style(raw_path=link_path, base_color=color),
            )
        else:
            txt.append(arg_disp, style=f"bold {color}")

        txt.append(")", style=f"bold {color}")
    else:
        txt.append(display_name, style=f"bold {color}")

    if status_icon:
        txt.append("  ")
        txt.append(status_icon, style=status_color)

    return txt


def _compact_summary_line(
    tool_name: str, args: dict, result: tools.ToolResult | None, cmd: str
) -> str:
    """Build the summary line for a compact tool result"""
    if result is not None and result.status != "ok":
        first_line = clip_visible(s=(result.output or "").strip().split("\n")[0], width=80)
        return first_line or _i18n(key="compact.error")

    if tool_name in ("web_search", "web_fetch"):
        if result is not None:
            out = result.output.strip()

            if not out:
                return ""

            # Match numbered web-search result rows such as "[1] ..."
            n_results = len(re.findall(r"(?m)^\[\d+\] ", out))

            if n_results:
                return _i18n(key="compact.results_n", n=n_results)

            # Match the web-fetch header emitted as "=== URL ==="
            m = re.match(r"^=== (.+?) ===\s*$", out.split("\n", 1)[0])

            if m:
                return clip_visible(s=m.group(1), width=120)

            return clip_visible(s=out.split("\n", 1)[0], width=80)

        return ""

    if tool_name == "image_search":
        if result is not None:
            out = (result.output or "").strip()

            if not out:
                return ""

            # Match image-search query headers such as "[Query 1: ...]"
            n_queries = len(re.findall(r"(?m)^\[Query \d+:", out))

            if n_queries >= 2 and not is_block_expanded(block_name="web_search"):
                return _i18n(key="compact.queries_n", n=n_queries)

        return ""

    if tool_name == "read":
        if result is not None:
            infos: list[str] = []

            for line in (result.output or "").split("\n"):
                s = line.strip()

                if s.startswith("[") and s.endswith("]"):
                    infos.append(s.strip("[]"))

            if not infos:
                return ""

            if len(infos) >= 2 and not is_block_expanded(block_name="memory"):
                return _i18n(key="compact.files_n", n=len(infos))

            display_infos = []

            for info in infos:
                path, separator, suffix = info.partition(" · ")
                relative = _relative_display_path(path=path)
                display = relative

                if separator:
                    display += separator + suffix

                display_infos.append(display)

            return "\n".join(display_infos)

        return ""

    if tool_name in ("docx", "pptx"):
        action = str(args.get("action", "")).lower()

        if action == "inspect":
            target = args.get("target")

            if isinstance(target, list):
                return f"{len(target)} blocks"

            if target is not None:
                return f"block {target}"

            return "document metadata"

        if action == "help":
            topic = args.get("topic")

            if topic:
                return str(topic)

            if tool_name == "docx":
                return "blocks"

            return "operations"

        if result is not None:
            out = (result.output or "").strip()

            if out:
                return clip_visible(s=out.split("\n", 1)[0], width=100)

        if action == "create":
            blocks = args.get("blocks")

            if isinstance(blocks, list):
                return f"{len(blocks)} blocks"

            return ""

        if action == "edit":
            if tool_name == "docx":
                ops = args.get("ops")
            else:
                ops = args.get("operations")

            if isinstance(ops, list):
                return f"{len(ops)} ops"

            return ""

        return ""

    if tool_name == "create_file":
        if result is None or result.status != "ok":
            return ""

        n = None

        if isinstance(args.get("content"), str):
            c = args["content"]
            n = c.count("\n")

            if c and not c.endswith("\n"):
                n += 1
        else:
            # Match the line-count phrase emitted by create_file
            m = re.search(r"(\d+)\s+lines", result.output or "")

            if m:
                n = int(m.group(1))

        if n is not None:
            return _i18n(key="compact.lines_n", n=n)

        return ""

    if tool_name == "shell":
        return clip_visible(s=cmd.split("\n", 1)[0], width=100)

    if tool_name == "patch_file":
        if result is not None:
            for line in (result.output or "").split("\n"):
                s = line.strip()

                if s.startswith(("✓", "⚠", "✗")) or "patch" in s.lower():
                    return clip_visible(s=s, width=100)

        return ""

    if result is not None:
        out = (result.output or "").strip()

        if out:
            first = clip_visible(s=out.split("\n", 1)[0], width=100)
            return first

    return ""


_EXPANDED_PREVIEW = False


def is_block_expanded(block_name: str) -> bool:
    """Return whether a named block is expanded in the current display mode"""
    return is_block_full(block_name=block_name, compact=not _EXPANDED_PREVIEW)


def set_expanded_preview(active: bool) -> None:
    """Set whether compact previews show their full content"""
    global _EXPANDED_PREVIEW
    _EXPANDED_PREVIEW = bool(active)


def is_expanded_preview() -> bool:
    """Return whether compact previews currently show full content"""
    return _EXPANDED_PREVIEW


def _preview_limit() -> int | None:
    """Return the default compact preview limit"""
    if _EXPANDED_PREVIEW:
        return None

    return int(ui.get("limits.compact_preview_lines", 8))


def _compact_preview_content(
    tool_name: str, args: dict, result: tools.ToolResult | None
) -> list | None:
    """Build rich compact-preview rows for a completed tool call"""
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
                f"   {ui.get('symbols.summary_prefix', '⎿  ')}{_i18n(key='compact.lines_n', n=n)}",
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

        for i, ln in enumerate(head, start=1):
            num = Text(f"      {str(i).rjust(num_w)} ", style=t(role="fg_primary"))
            code = Syntax(
                ln or " ",
                lexer,
                theme="monokai",
                line_numbers=False,
                padding=(0, 0),
                background_color="default",
                word_wrap=False,
            ).highlight(ln or " ")

            if code.plain.endswith("\n"):
                code.right_crop(1)

            code_width = max(1, console.width - visible_width(s=num.plain))
            wrapped = _wrap_styled_text(text=code, width=code_width)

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
                    )
                )

        if total > len(head):
            rest = total - len(head)
            out.append(
                styled_count_text(
                    message=_i18n(key="compact.more_lines", n=rest),
                    n=rest,
                    prefix="        ",
                    base_style=f"italic {t(role='dim_text')}",
                    number_style=f"bold {t(role='info')}",
                )
            )

        return out

    if tool_name == "shell" and result is not None:
        output = (result.output or "").rstrip("\n")

        if not output:
            return None

        lines = output.split("\n")
        total = len(lines)

        if is_block_expanded(block_name=tool_name):
            limit = None
        else:
            limit = int(ui.get("limits.compact_preview_lines_shell", 5))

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
                    base_style="dim italic",
                    number_style=f"bold {t(role='info')}",
                )
            )

        for i, ln in enumerate(head, start=offset + 1):
            num = Text(f"      {str(i).rjust(num_w)} ", style=t(role="fg_primary"))
            out.append(num + Text(ln))

        if offset == 0 and total > len(head):
            rest = total - len(head)
            out.append(
                styled_count_text(
                    message=_i18n(key="compact.more_lines", n=rest),
                    n=rest,
                    prefix="        ",
                    base_style="dim italic",
                    number_style=f"bold {t(role='info')}",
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

        indent = "   "

        if not is_block_expanded(block_name=tool_name):
            return [
                styled_count_text(
                    message=_i18n(key="compact.queries_n", n=len(queries)),
                    n=len(queries),
                    prefix=f"{indent}\u23bf ",
                    base_style=f"italic {t(role='dim_text')}",
                    number_style=f"bold {t(role='info')}",
                )
            ]

        out: list = []

        for i, query in enumerate(queries):
            if i == 0:
                prefix = "\u23bf "
            else:
                prefix = "  "

            out.append(Text(f"{indent}{prefix}{query}", style=t(role="info")))

        return out

    if tool_name == "lsp_references" and result is not None and result.status == "ok":
        return _compact_result_list_preview(result=result)

    if tool_name == "image_search" and result is not None and result.status == "ok":
        if not is_block_expanded(block_name=tool_name):
            return None

        output = (result.output or "").strip()

        if not output:
            return None

        lines = output.split("\n")
        out: list = []

        for ln in lines:
            out.append(Text(f"   {ln}"))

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


def _compact_read_preview(result: tools.ToolResult, args: dict | None = None) -> list | None:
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

        line = Text(f"   {ui.get('symbols.summary_prefix', '⎿  ')}", style=t(role="info"))
        line.append(
            _relative_display_path(path=path),
            style=_file_link_style(raw_path=path, base_color="info"),
        )

        if suffix:
            line.append(f" · {suffix}", style=t(role="info"))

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
    indent = "   "

    for i, txt in enumerate(info_texts):
        if i == 0:
            prefix = "\u23bf "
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
                _relative_display_path(path=path_part),
                style=_file_link_style(raw_path=path_part, base_color="info"),
            )

        if suffix_part:
            line.append(f" · {suffix_part}", style=t(role="info"))

        out.append(line)

    if out:
        return out

    return None


def _compact_result_list_preview(result: tools.ToolResult) -> list | None:
    """Build a compact list preview for LSP result rows"""
    output = (result.output or "").rstrip("\n")

    if not output:
        return None

    rows = [line for line in output.split("\n") if line.strip()]

    if not rows:
        return None

    out: list = []

    if is_block_expanded(block_name="lsp_references"):
        limit = None
    else:
        limit = 2

    if limit is None:
        head = rows
    else:
        head = rows[:limit]

    for ln in head:
        out.append(Text("      " + ln.strip(), style=t(role="dim_text")))

    if len(rows) > len(head):
        rest = len(rows) - len(head)
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=rest),
                n=rest,
                prefix="        ",
                base_style=f"italic {t(role='dim_text')}",
                number_style=f"bold {t(role='info')}",
            )
        )

    return out


def _compact_memory_preview(result: tools.ToolResult) -> list | None:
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
                f"   {ui.get('symbols.summary_prefix', '⎿  ')}{', '.join(meta_parts)}",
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
                base_style=f"italic {t(role='dim_text')}",
                number_style=f"bold {t(role='info')}",
            )
        )

    return out or None


def _compact_memory_catalog_preview(result: tools.ToolResult) -> list | None:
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
            prefix = ui.get("symbols.summary_prefix", "⎿  ")
            style = t(role="info")
        else:
            prefix = "   "
            style = t(role="dim_text")

        out.append(
            Text(
                f"   {prefix}{line}",
                style=style,
            )
        )

    if limit is not None and len(rows) > limit:
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=len(rows) - limit),
                n=len(rows) - limit,
                prefix="      ",
                base_style=f"italic {t(role='dim_text')}",
                number_style=f"bold {t(role='info')}",
            )
        )

    return out


def _compact_patch_preview(args: dict, result: tools.ToolResult) -> list:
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
                f"   {ui.get('symbols.summary_prefix', '⎿  ')}{summary}",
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
                hunk["before_lines"] = hunk["before_lines"][overlap:]
                hunk["before_start"] += overlap
                hunk["before_new_start"] += overlap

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

    def _highlight(line: str) -> Text:
        """Syntax-highlight one patch row"""
        rendered = Syntax(
            line or " ",
            lexer,
            theme="monokai",
            line_numbers=False,
            padding=(0, 0),
            background_color="default",
            word_wrap=False,
        ).highlight(line or " ")

        if rendered.plain.endswith("\n"):
            rendered.right_crop(1)

        return rendered

    bg_del = ui.get("diff_colors.bg_delete") or t(role="diff_del_bg")
    bg_add = ui.get("diff_colors.bg_add") or t(role="diff_add_bg")
    fg_del = ui.get("diff_colors.fg_delete") or t(role="diff_del_fg")
    fg_add = ui.get("diff_colors.fg_add") or t(role="diff_add_fg")
    prefix_del = str(ui.get("diff_colors.prefix_delete", "- "))
    prefix_add = str(ui.get("diff_colors.prefix_add", "+ "))
    hunk_separator = str(ui.get("symbols.patch_hunk_separator", "…"))
    mode = str(ui.get("diff.mode", "inline") or "inline").lower().replace("-", "_")

    if mode not in {"inline", "side_by_side"}:
        mode = "inline"

    if mode == "side_by_side":
        hunk_separator = "…"

    max_num = max(
        [1]
        + [h["old_start"] + max(0, len(h["old_lines"]) - 1) for h in hunks]
        + [h["new_start"] + max(0, len(h["new_lines"]) - 1) for h in hunks]
        + [h["before_new_start"] + max(0, len(h["before_lines"]) - 1) for h in hunks]
        + [h["after_new_start"] + max(0, len(h["after_lines"]) - 1) for h in hunks]
        + [h["after_old_start"] + max(0, len(h["after_lines"]) - 1) for h in hunks]
    )
    num_w = len(str(max_num))

    def _inline_row(number: int, line: str, sign: str, fg: str, bg: str) -> list[Text]:
        """Build wrapped inline diff rows"""
        prefix = Text(f"      {str(number).rjust(num_w)} ", style=t(role="fg_primary"))
        sign_text = Text(sign, style=f"bold {fg} on {bg}")
        body_width = max(
            8,
            console.width - visible_width(s=prefix.plain) - visible_width(s=sign) - 2,
        )
        rows = []

        for index, body in enumerate(
            _wrap_styled_text(text=_highlight(line), width=body_width)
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

    separator = str(ui.get("symbols.diff_separator", "  │  "))
    side_fixed = 6 + num_w + 1 + len(prefix_del) + 6 + num_w + 1 + len(prefix_add) + len(separator)
    side_cell_width = max(8, (console.width - side_fixed) // 2)
    side_separator_column = 6 + num_w + 1 + len(prefix_del) + side_cell_width + len(separator) // 2

    def _side_row(
        old_number: int | None,
        old_line: str | None,
        new_number: int | None,
        new_line: str | None,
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
            old_style = f"bold {fg_del} on {bg_del}"
            new_style = f"bold {fg_add} on {bg_add}"
            old_background = f"on {bg_del}"
            new_background = f"on {bg_add}"

        if old_number is None:
            old_bodies: list[Text | None] = [None]
        else:
            old_bodies = list(
                _wrap_styled_text(text=_highlight(old_line or ""), width=cell_width)
            )

        if new_number is None:
            new_bodies: list[Text | None] = [None]
        else:
            new_bodies = list(
                _wrap_styled_text(text=_highlight(new_line or ""), width=cell_width)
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

                if unchanged:
                    old_body.stylize("dim")

                row.append_text(old_body)

            row.append(separator, style="dim")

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

                if unchanged:
                    new_body.stylize("dim")

                row.append_text(new_body)

            rows.append(row)

        return rows

    def _context_row(old_number: int, new_number: int, line: str) -> list[Text]:
        """Build wrapped unchanged context using the active diff layout"""
        if mode == "side_by_side" and console.width >= 72:
            return _side_row(
                old_number=old_number,
                old_line=line,
                new_number=new_number,
                new_line=line,
                unchanged=True,
            )

        prefix = Text(
            f"      {str(new_number).rjust(num_w)} {' ' * len(prefix_add)}",
            style=t(role="fg_primary"),
        )
        body_width = max(8, console.width - visible_width(s=prefix.plain) - 2)
        rows = []

        for index, body in enumerate(
            _wrap_styled_text(text=_highlight(line=line), width=body_width)
        ):
            body.stylize("dim")

            if index == 0:
                rows.append(prefix + body)
            else:
                rows.append(Text(" " * visible_width(s=prefix.plain)) + body)

        return rows

    shown_rows = 0
    rendered_hunks = 0

    for _hunk_index, hunk in enumerate(hunks):
        old_lines = hunk["old_lines"]
        new_lines = hunk["new_lines"]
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

        for offset, line in enumerate(before_lines):
            out.extend(_context_row(
                old_number=hunk["before_start"] + offset,
                new_number=hunk["before_new_start"] + offset,
                line=line,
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
                    _inline_row(hunk["old_start"] + offset, line, prefix_del, fg_del, bg_del)
                )
                remaining -= 1
                shown_rows += 1

            for offset, line in enumerate(new_lines):
                if remaining <= 0:
                    break

                out.extend(
                    _inline_row(hunk["new_start"] + offset, line, prefix_add, fg_add, bg_add)
                )
                remaining -= 1
                shown_rows += 1

        for offset, line in enumerate(after_lines):
            out.extend(_context_row(
                old_number=hunk["after_old_start"] + offset,
                new_number=hunk["after_new_start"] + offset,
                line=line,
            ))

    rest_rows = max(0, total_rows - shown_rows)

    if rest_rows:
        out.append(
            styled_count_text(
                message=_i18n(key="compact.more_lines", n=rest_rows),
                n=rest_rows,
                prefix="        ",
                base_style=f"italic {t(role='dim_text')}",
                number_style=f"bold {t(role='info')}",
            )
        )

    return out


def _show_tool_compact(
    call: tools.ToolCall | None,
    result: tools.ToolResult | None,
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

    args = prepare_display_args(args=raw_args, tool_name=tool_name)

    is_ok = True
    icon = ""
    status_color = "green"

    if skipped:
        icon = "■ skipped (interrupted)"
        status_color = t(role="warning")
    elif result is not None:
        is_ok = result.status == "ok"

        if is_ok:
            icon = "✓"
        elif result.exit_code == -1:
            icon = "✗"
        else:
            icon = f"✗ exit {result.exit_code}"

        if is_ok:
            status_color = "green"
        else:
            status_color = "red"

    if result is not None:
        elapsed = result.elapsed or 0.0
    else:
        elapsed = 0.0

    time_str = _format_elapsed(elapsed=elapsed)

    if skipped:
        status_full = icon
    elif icon:
        status_full = f"{icon}{time_str}{_format_tool_tokens(call=call, result=result)}"
    else:
        status_full = ""

    parts: list = [
        _compact_title_text(
            tool_name=tool_name,
            args=args,
            status_icon=status_full,
            status_color=status_color,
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
    )

    if summary:
        if result is not None and result.status != "ok":
            sum_color = t(role="error")
        else:
            sum_color = t(role="info")

        lines = summary.split("\n")
        single = len(lines) == 1

        for i, line in enumerate(lines):
            if single:
                indent = "   "
                prefix = ui.get("symbols.summary_prefix", "⎿  ")
            else:
                indent = "   "

                if i == len(lines) - 1:
                    prefix = ui.get("symbols.tree_last", "└─ ")
                else:
                    prefix = ui.get("symbols.tree_branch", "├─ ")

            rendered = Text(f"{indent}{prefix}{line}", style=sum_color)

            if "ctrl+o" in line.lower():
                # Match the first visible count in an expandable summary row
                count_match = re.search(r"\d+", line)

                if count_match:
                    start = len(indent) + len(prefix) + count_match.start()
                    rendered.stylize(
                        f"bold {t(role='info')}",
                        start,
                        start + len(count_match.group(0)),
                    )

            parts.append(rendered)

    print_block(renderable=Group(*parts))


def show_tool_combined(
    call: tools.ToolCall,
    result: tools.ToolResult,
    subtitle: str = "",
):
    """Render one panel with command arguments above its result output"""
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


def show_scan_combined(pairs: list[tuple[tools.ToolCall, tools.ToolResult]]) -> None:
    """Render adjacent read and grep results as one compact block"""
    if not pairs:
        return

    n = len(pairs)
    names = {call.tool_name for call, _ in pairs}
    all_ok = all(r.status == "ok" for _, r in pairs)

    if all_ok:
        icon = "✓"
        status_color = "green"
    else:
        icon = "✗"
        status_color = "red"

    total_elapsed = sum((r.elapsed or 0.0) for _, r in pairs)
    time_str = _format_elapsed(elapsed=total_elapsed)

    total_tk = sum(count_tokens(text=r.output) for _, r in pairs)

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

    _store_scan_group(pairs=pairs)

    status_text = f"{icon}{time_str} ↑{format_tokens(n=total_tk)}"

    if names == {"read"}:
        parts: list = [
            _compact_title_text(
                tool_name="read",
                args={"_combined_read_count": n},
                status_icon=status_text,
                status_color=status_color,
            )
        ]
    else:
        read_disp, read_color = tool_display(tool_name="read", default=("Read", "cyan"))
        grep_disp, grep_color = tool_display(tool_name="grep", default=("Grep", "cyan"))

        if "read" in names:
            display, color = f"{read_disp} + {grep_disp}", read_color
        else:
            display, color = grep_disp, grep_color

        title = Text()
        title.append(display, style=f"bold {color}")
        title.append("  ")
        title.append(status_text, style=status_color)
        parts = [title]

    if not info_items:
        print_block(renderable=Group(*parts))
        return

    if is_block_expanded(block_name=synthetic_name):
        indent = "   "

        for i, (path, suffix) in enumerate(info_items):
            if i == 0:
                prefix = "\u23bf "
            else:
                prefix = "  "

            line = Text()
            line.append(f"{indent}{prefix}", style=t(role="info"))
            line.append(
                _relative_display_path(path=path),
                style=_file_link_style(raw_path=path, base_color="info"),
            )
            line.append(f" · {suffix}", style=t(role="info"))
            parts.append(line)
    else:
        indent = "   "

        if names == {"read"}:
            count_key = "compact.files_n"
        else:
            count_key = "compact.scans_n"

        parts.append(
            styled_count_text(
                message=_i18n(key=count_key, n=n),
                n=n,
                prefix=f"{indent}\u23bf ",
                base_style=f"italic {t(role='dim_text')}",
                number_style=f"bold {t(role='info')}",
            )
        )

    print_block(renderable=Group(*parts))


def _format_grep_info(call: tools.ToolCall, result: tools.ToolResult) -> tuple[str, str]:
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

    return path, " · ".join(suffix_parts) or "grep"


def _format_read_info(call: tools.ToolCall, result: tools.ToolResult) -> tuple[str, str] | None:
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

    if "·" in info:
        suffix = info.split("·", 1)[-1].strip()
    else:
        li = info.find("lines")

        if li >= 0:
            suffix = info[li:].strip()

    return (path, suffix)


def render_md_panel(text: str, subtitle: str = "", message_num: int = 0):
    """Render and store one assistant Markdown response"""
    _store_assistant(text=text, subtitle=subtitle, message_num=message_num)
    text = latex_to_unicode(text=text)
    md = ResponseMarkdown(
        escape_md_underscores(text=text), code_theme="monokai", inline_code_theme="monokai"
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
    header.append("● ", style=f"bold {t(role='success')}")

    if first_line and not is_block:
        header.append(Text.from_markup(inline_md(text=first_line)))

        if not rest:
            return header

        rest_md = ResponseMarkdown(
            escape_md_underscores(text=rest),
            code_theme="monokai",
            inline_code_theme="monokai",
        )
        return Group(header, rest_md)

    return Group(header, md)
