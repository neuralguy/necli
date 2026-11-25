import json
import re

from rich.text import Text

from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.tokens import TokenCounter
from necli.interfaces.cli.ui.agent.renderer_primitives import tool_summary_prefix
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.dependencies import UiDependencies
from necli.interfaces.cli.ui.formatting import format_tokens
from necli.interfaces.cli.ui.text_layout import clip_visible
from necli.interfaces.shared.localization import Localization


def file_link_style(raw_path: str, base_color: str, *, resolve_path) -> str:
    """Build Rich link styling for one filesystem path"""
    if not raw_path:
        return f"{ui_for_render().get(path='styles.strong')} {base_color}"

    return (
        f"{ui_for_render().get(path='styles.file_link')} {base_color} "
        f"link {resolve_path(path=raw_path).resolve().as_uri()}"
    )


def format_elapsed(elapsed: float, *, localization: Localization) -> str:
    """Format a tool duration for compact display"""
    if elapsed < 0.05:
        return ""

    return " " + localization.format_duration(seconds=elapsed, decimal_seconds=True)


def format_tool_tokens(
    call: ToolCall | None,
    result: ToolResult,
    *,
    token_counter: TokenCounter,
    ui: UiDependencies,
) -> str:
    """Format aggregate tool-result token usage with the configured markers"""
    read_tools = {"read", "grep", "web_search", "web_fetch", "skill"}
    write_tools = {"create_file", "patch_file"}
    input_symbol = ui.settings.get(key="symbols.input_tokens")
    output_symbol = ui.settings.get(key="symbols.output_tokens")
    tool_name = result.name
    model_output = result.model_output

    if model_output is None:
        model_output = result.output

    args: dict = {}

    if call is not None:
        tool_name = call.tool_name
        args = call.args

    if tool_name in ("docx", "pptx"):
        if str(args.get("action", "")).lower() == "inspect":
            read_tools.add(tool_name)
        else:
            write_tools.add(tool_name)

    if tool_name in read_tools:
        return f" {input_symbol}{format_tokens(n=token_counter.count(text=model_output))}"

    payload = json.dumps(args, ensure_ascii=False, default=str)

    if tool_name in write_tools:
        return f" {output_symbol}{format_tokens(n=token_counter.count(text=payload))}"

    return (
        f" {input_symbol}{format_tokens(n=token_counter.count(text=model_output))}"
        f" {output_symbol}{format_tokens(n=token_counter.count(text=payload))}"
    )


def tasks_preview(*, result: ToolResult, expanded: bool, ui: UiDependencies) -> list[Text]:
    """Render task snapshots as readable job, phase and worker rows"""
    jobs = result.data["shell_jobs"]
    runs = result.data["subagent_runs"]
    rows = []
    separator = ui.settings.get(key="symbols.separator")
    summary = f"{ui.localization.t(key='tasks.shell_jobs', n=len(jobs))}{separator}{ui.localization.t(key='tasks.subagent_runs', n=len(runs))}"

    if not jobs and not runs:
        summary = ui.localization.t(key="tasks.no_matches")

    prefix = tool_summary_prefix(
        marker=ui.settings.get(key="symbols.summary_prefix"),
        indent=ui.settings.get(key="spacing.tool_summary_indent"),
        gap=ui.settings.get(key="spacing.tool_summary_gap"),
    )
    rows.append(
        Text(
            f"{prefix}{summary}",
            style=t(role="info", settings=ui.settings),
        )
    )

    for job in jobs:
        duration = ui.localization.format_duration(seconds=job["elapsed_seconds"], decimal_seconds=True)
        rows.append(Text(f"      {job['id']}  [{job['status']}]  {duration}", style=t(role="info", settings=ui.settings)))
        rows.append(Text(f"        {job['command']}", style=t(role="fg_primary", settings=ui.settings)))

        if expanded:
            rows.append(Text(
                f"        {ui.localization.t(key='tasks.cwd')}: {job['cwd']}{separator}"
                f"{ui.localization.t(key='tasks.exit')}: {job['exit_code']}"
                f"{separator}{ui.localization.t(key='tasks.cancel')}: {job['cancel_requested']}",
                style=t(role="dim_text", settings=ui.settings),
            ))

            for line in job["output"].splitlines():
                rows.append(Text(f"        {line}"))

    for run in runs:
        duration = ui.localization.format_duration(seconds=run["elapsed_seconds"], decimal_seconds=True)
        rows.append(Text(f"      {run['name'] or run['id']}  [{run['status']}]  {duration}", style=t(role="info", settings=ui.settings)))
        rows.append(Text(f"        ID: {run['id']}", style=t(role="dim_text", settings=ui.settings)))

        for phase in run["phases"]:
            rows.append(Text(f"        {phase['name']}  [{phase['status']}]", style=f"{ui.settings.get(key='styles.strong')} {t(role='fg_primary', settings=ui.settings)}"))

            for worker in run["workers"]:
                if worker["index"] not in phase["workers"]:
                    continue

                label = worker.get("label") or worker["role"]
                rows.append(Text(
                    f"          #{worker['index']} {label}  [{worker['status']}]  "
                    f"{worker['role']}{separator}{worker['model_label']}",
                    style=t(role="fg_primary", settings=ui.settings),
                ))

                if expanded:
                    dependencies = worker.get("depends_on", [])
                    rows.append(Text(
                        f"            {ui.localization.t(key='tasks.dependencies')}: {dependencies}{separator}"
                        f"{ui.localization.t(key='tasks.iteration')}: {worker['iteration']}{separator}"
                        f"{ui.localization.t(key='tasks.cancel')}: {worker['cancel_requested']}",
                        style=t(role="dim_text", settings=ui.settings),
                    ))
                    rows.append(Text(f"            {worker['prompt']}"))

                    for call in worker["calls"]:
                        state = "running"

                        if call["finished_at"] is not None:
                            state = call["result"]["status"]

                        rows.append(Text(f"            {call['call']['tool_name']}  [{state}]  {call['call']['command']}"))

                    for line in worker["output"].splitlines():
                        rows.append(Text(f"            {line}"))

    if not expanded and len(rows) > 9:
        hidden = len(rows) - 9
        rows = rows[:9]
        rows.append(Text(f"      {ui.localization.t(key='tasks.more_rows', n=hidden)}{separator}Ctrl+O", style=t(role="dim_text", settings=ui.settings)))

    return rows


def compact_title_text(
    tool_name: str,
    args: dict,
    *,
    workdir: str,
    display_metadata,
    format_path,
    title_arg,
    expanded,
    link_style,
    status_icon: str = "",
    status_color: str = "",
    lead_frame: str = "",
    ui: UiDependencies,
) -> Text:
    """Build the title line for a compact tool block"""
    display_name, color = display_metadata(tool_name=tool_name)
    is_background_shell = tool_name == "shell" and args.get("background") is True

    if is_background_shell:
        display_name = display_name.split(" ", 1)[-1]

    if tool_name in ("docx", "pptx"):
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
        txt.append(ui.settings.get(key="symbols.hourglass"), style=t(role="dim_text", settings=ui.settings))
        txt.append(" ")

    raw_path = args.get("path", "")

    if not raw_path and tool_name == "read":
        paths = args.get("paths")

        if paths:
            if isinstance(paths, (list, tuple)):
                raw_path = paths
            else:
                raw_path = str(paths)

    path_disp = format_path(path=raw_path, workdir=workdir)
    arg_disp = path_disp
    combined_read_count = args.get("_combined_read_count")

    if tool_name == "read" and combined_read_count:
        arg_disp = ""

        if expanded(block_name="read"):
            arg_disp = f"{combined_read_count} files"

    search_queries = args.get("queries")
    grouped_search = tool_name == "web_search" and isinstance(search_queries, list) and len(search_queries) > 1

    if grouped_search:
        arg_disp = ""

        if expanded(block_name="web_search"):
            arg_disp = f"{len(search_queries)} queries"

    if tool_name == "grep" and args.get("pattern"):
        pat = str(args["pattern"])[:60]
        arg_disp = pat

        if path_disp:
            arg_disp = f"{pat} -> {path_disp}"

    is_file_path = bool(path_disp) and tool_name != "grep"

    if not arg_disp and not grouped_search:
        title_arg_key = title_arg(tool_name=tool_name)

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
        txt.append(f"{display_name}(", style=f"{ui.settings.get(key='styles.strong')} {color}")
        link_path: str | None = None

        if is_file_path:
            if isinstance(raw_path, str):
                link_path = raw_path
            elif path_disp and isinstance(path_disp, str) and tool_name == "read":
                link_path = path_disp

        if link_path:
            txt.append(
                arg_disp,
                style=link_style(
                    raw_path=link_path,
                    base_color=t(role="dim_text", settings=ui.settings),
                ),
            )
        else:
            txt.append(arg_disp, style=t(role="dim_text", settings=ui.settings))

        txt.append(")", style=f"{ui.settings.get(key='styles.strong')} {color}")
    else:
        txt.append(display_name, style=f"{ui.settings.get(key='styles.strong')} {color}")

    if status_icon:
        txt.append("  ")
        txt.append(status_icon, style=status_color)

    return txt


def compact_summary_line(
    tool_name: str,
    args: dict,
    result: ToolResult | None,
    cmd: str,
    *,
    workdir: str,
    relative_path,
    ui: UiDependencies,
    token_counter: TokenCounter,
) -> str:
    """Build the summary line for a compact tool result"""
    output_width = ui.settings.get(key="limits.tool_summary_output_width")

    if result is not None and result.status != "ok":
        first_line = clip_visible(
            s=(result.output or "").strip().split("\n")[0],
            width=ui.settings.get(key="limits.tool_summary_error_width"),
        )
        return first_line or ui.localization.t(key="compact.error")

    if tool_name == "subagent":
        return args.get("label", "")

    if tool_name in ("web_search", "web_fetch"):
        if result is not None:
            data = result.data

            if data.get("results") is not None:
                return ui.localization.t(key="compact.results_n", n=len(data["results"]))

            urls = data.get("urls")

            if urls:
                return clip_visible(
                    s=str(urls[0]),
                    width=ui.settings.get(key="limits.tool_summary_url_width"),
                )

            return ""

        return ""

    if tool_name == "read":
        if result is not None:
            path = result.data.get("path")
            line_count = result.data.get("line_count")

            if path and line_count is not None:
                for effect in result.effects:
                    if (
                        effect.kind == "read"
                        and effect.start is not None
                        and effect.end is not None
                        and line_count
                    ):
                        return f"{relative_path(path=str(path), workdir=workdir)}{ui.settings.get(key='symbols.separator')}{ui.localization.t(key='compact.line_range', start=effect.start, end=effect.end)}"

                return f"{relative_path(path=str(path), workdir=workdir)}{ui.settings.get(key='symbols.separator')}{ui.localization.t(key='compact.lines_n', n=line_count)}"

        return ""

    if tool_name in ("docx", "pptx"):
        action = str(args.get("action", "")).lower()

        if action == "inspect":
            target = args.get("target")

            if isinstance(target, list):
                return ui.localization.t(key="compact.blocks_n", n=len(target))

            if target is not None:
                return ui.localization.t(key="compact.block_id", id=target)

            return ui.localization.t(key="compact.document_metadata")

        if action == "help":
            topic = args.get("topic")

            if topic:
                return str(topic)

            if tool_name == "docx":
                return ui.localization.t(key="compact.blocks_label")

            return ui.localization.t(key="compact.operations")

        if result is not None:
            out = (result.output or "").strip()

            if out:
                return clip_visible(s=out.split("\n", 1)[0], width=output_width)

        if action == "create":
            blocks = args.get("blocks")

            if isinstance(blocks, list):
                return ui.localization.t(key="compact.blocks_n", n=len(blocks))

            return ""

        if action == "edit":
            if tool_name == "docx":
                ops = args.get("ops")
            else:
                ops = args.get("operations")

            if isinstance(ops, list):
                return ui.localization.t(key="compact.ops_n", n=len(ops))

            return ""

        return ""

    if tool_name == "create_file":
        if result is None or result.status != "ok":
            return ""

        line_count = None

        if isinstance(args.get("content"), str):
            content = args["content"]
            line_count = content.count("\n")

            if content and not content.endswith("\n"):
                line_count += 1
        else:
            match = re.search(r"(\d+)\s+lines", result.output or "")

            if match:
                line_count = int(match.group(1))

        if line_count is not None:
            return ui.localization.t(key="compact.lines_n", n=line_count)

        return ""

    if tool_name == "shell":
        return clip_visible(s=cmd.split("\n", 1)[0], width=output_width)

    if tool_name == "patch_file":
        if result is not None:
            for line in (result.output or "").split("\n"):
                text = line.strip()

                if text.startswith(("✓", "⚠", "✗")) or "patch" in text.lower():
                    return clip_visible(s=text, width=output_width)

            return clip_visible(
                s=(result.output or "").strip().split("\n", 1)[0],
                width=output_width,
            )

        return ""

    if result is not None:
        output = (result.output or "").strip()

        if output:
            return clip_visible(s=output.split("\n", 1)[0], width=output_width)

    return ""
