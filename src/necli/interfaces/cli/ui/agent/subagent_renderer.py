from rich.text import Text

from necli.interfaces.cli.ui.agent.tool_read_model import tool_title_arg
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.text_layout import clip_visible, visible_width
from necli.interfaces.shared.formatting import format_tokens


def tool_activity(*, call):
    """Derive a compact title and display marker for one tool call"""
    args = call.args
    hint = call.command

    if call.tool_name == "shell":
        command = args.get("command") or call.command

        if command:
            hint = command.splitlines()[0]
    else:
        value = args.get("path")

        if value is None:
            value = args.get("paths")

        if value is None:
            key = tool_title_arg(tool_name=call.tool_name)

            if key:
                value = args.get(key)

        if isinstance(value, (list, tuple)):
            items = []

            for item in value[:3]:
                if isinstance(item, dict):
                    item = item.get("path", item)

                items.append(clip_visible(s=str(item), width=60))

            hint = ", ".join(items)

            if len(value) > 3:
                hint += ", …"
        elif value:
            hint = clip_visible(s=str(value), width=80)

    emoji = (ui_for_render().tool(name=call.tool_name).get("emoji") or "•").strip()
    return hint, emoji


def execution_lines(
    *, buffer, width: int, full: bool = False, wrap_text, scan_group, argument_lines
):
    """Build compact or full execution history from a subagent read model"""
    width = max(20, width)
    out = [Text("Task", style=f"bold {t(role='accent')}")]
    out.extend(
        Text(f"  {line}", style=t(role="fg_primary"))
        for line in wrap_text(text=buffer.prompt.strip() or "(empty)", width=width)
    )
    responses = dict(buffer.response_history)

    if buffer.streaming_text.strip():
        responses[buffer.iteration] = buffer.streaming_text

    iterations = sorted(set(responses) | {event.iteration for event in buffer.tool_events})

    for iteration in iterations:
        events = [event for event in buffer.tool_events if event.iteration == iteration]
        response = responses.get(iteration, "").strip()

        if response:
            out.append(Text(""))

            if iteration == buffer.iteration:
                out.append(Text("Response", style=f"bold {t(role='accent')}"))
                response_style = t(role="fg_primary")
            else:
                response_style = t(role="dim_text")

            out.extend(
                Text(f"  {line}", style=response_style)
                for line in wrap_text(text=response, width=max(12, width - 2))
            )

        index = 0

        while index < len(events):
            group_end = index

            if not full:
                while (
                    group_end < len(events)
                    and events[group_end].tool_name in ("read", "grep")
                    and events[group_end].status == "done"
                ):
                    group_end += 1

            if group_end - index >= 2:
                out.append(scan_group(group=events[index:group_end], width=width))
                index = group_end
                continue

            event = events[index]
            index += 1

            if event.status == "done":
                mark = "✓"
                style = t(role="success")
            elif event.status == "error":
                mark = "✗"
                style = t(role="error")
            else:
                mark = "◯"
                style = t(role="magenta")

            label = str(ui_for_render().tool(name=event.tool_name).get("label") or event.tool_name)

            if full:
                out.append(Text(""))
                out.append(Text(f"  {mark} {event.emoji} {label}", style=style))

                if event.command:
                    out.extend(
                        Text(f"    {line}", style=t(role="dim_text"))
                        for line in wrap_text(text=event.command, width=max(12, width - 4))
                    )

                arguments = []

                if event.arguments:
                    arguments = argument_lines(tool_name=event.tool_name, arguments=event.arguments)

                if arguments:
                    out.append(Text("    Arguments", style=f"bold {t(role='accent')}"))
                    out.extend(
                        Text(f"      {line}", style=t(role="dim_text")) for line in arguments
                    )

                if event.full_output:
                    out.append(Text("    Output", style=f"bold {t(role='accent')}"))
                    out.extend(
                        Text(f"      {line}", style=t(role="fg_primary"))
                        for line in wrap_text(text=event.full_output, width=max(12, width - 6))
                    )

                if event.status != "running":
                    out.append(
                        Text(
                            f"    {format_duration(seconds=event.elapsed, decimal_seconds=True)}",
                            style="dim",
                        )
                    )

                continue

            detail = " ".join(event.command.split())

            if event.status == "error" and event.output.strip():
                reason = " ".join(event.output.split())

                if detail:
                    detail = f"{detail} — {reason}"
                else:
                    detail = reason

            elapsed = ""

            if event.status != "running":
                elapsed = f"  {format_duration(seconds=event.elapsed, decimal_seconds=True)}"

            line = Text(f"  {mark} {event.emoji} {label}", style=style)
            detail_budget = width - visible_width(s=line.plain) - visible_width(s=elapsed) - 2

            if detail and detail_budget >= 4:
                detail_text = Text(text=detail, style=t(role="dim_text"))
                detail_text.truncate(max_width=detail_budget, overflow="ellipsis")
                line.append(text="  ")
                line.append_text(text=detail_text)

            line.append(text=elapsed, style="dim")
            line.truncate(max_width=width, overflow="ellipsis")
            out.append(line)

    if buffer.error:
        out.append(Text(""))
        out.extend(
            Text(f"Error: {line}", style=t(role="error"))
            for line in wrap_text(text=buffer.error, width=width)
        )

    if len(out) <= 2:
        out.append(Text(f"  {tr(key='subagent.no_output')}", style="dim"))

    return out


class SubagentRenderer:
    """Render a subagent read model without copying its mutable execution facts"""

    def __init__(self, *, buffer):
        """Store the read model displayed by this renderer"""
        self.buffer = buffer

    def status_glyph(self):
        """Return the current status glyph and Rich style"""
        if self.buffer.status == "done":
            return "✓", f"bold {t(role='success')}"

        if self.buffer.status == "error":
            return "✗", "bold red"

        return "◯", "dim"

    def token_metrics(self):
        """Format cache, input, and output token counts"""
        buffer = self.buffer
        return f"c{format_tokens(tokens=buffer.cache_read_tokens)} ↑{format_tokens(tokens=buffer.input_tokens)} ↓{format_tokens(tokens=buffer.output_tokens)}"

    def head_left(self):
        """Build the detail heading from task identity and current status"""
        buffer = self.buffer
        glyph, style = self.status_glyph()
        text = Text(text=f"{glyph} ", style=style)
        text.append(text=buffer.label or f"Sub{buffer.index + 1}", style=style)

        for value in (buffer.phase, buffer.preset, buffer.role, buffer.model_label):
            if value:
                text.append(text=f" · {value}", style="dim")

        if buffer.depends_on:
            dependencies = ",".join(str(value) for value in buffer.depends_on)
            text.append(text=f" · ↷ {dependencies}", style="dim")

        return text

    def action_line(self):
        """Build a current activity or completion summary"""
        buffer = self.buffer

        if buffer.status == "done":
            text = f"done · {buffer.iteration} iter"

            if buffer.files_changed:
                text += f" · {buffer.files_changed} files"

            return Text(text=text, style="dim")

        if buffer.status == "error":
            return Text(
                text=f"error — {clip_visible(s=buffer.error or 'unknown', width=80)}",
                style=t(role="error"),
            )

        if buffer.status == "streaming":
            lines = buffer.streaming_text.count("\n") + 1
            return Text(
                text=f"iter {buffer.iteration + 1} — streaming ({lines} lines)", style="dim"
            )

        if buffer.status == "tools" and buffer.tool_events:
            event = buffer.tool_events[-1]

            if event.status == "running":
                return Text(
                    text=f"iter {buffer.iteration + 1} — {event.emoji} {event.tool_name} {clip_visible(s=event.command, width=48)}",
                    style=t(role="magenta"),
                )

        if buffer.status == "queued":
            return Text(text=tr(key="subagent.queued"), style="dim")

        return Text(text="starting", style="dim")

    def emoji_trail(self, *, budget):
        """Build a bounded trail of recent tool result indicators"""
        text = Text()
        count = max(0, budget // 3)
        events = []

        if count:
            events = self.buffer.tool_events[-count:]

        if len(events) < len(self.buffer.tool_events):
            text.append(text="… ", style="dim")

        for event in events:
            if event.status == "done":
                glyph = "✓"
                style = t(role="success")
            elif event.status == "error":
                glyph = "✗"
                style = t(role="error")
            else:
                glyph = "◯"
                style = "dim"

            text.append(text=f"{glyph}{event.emoji} ", style=style)

        return text

    def render_block(self, *, width, wrap_words):
        """Build the detailed status block for one task"""
        buffer = self.buffer
        head = self.head_left()
        right = f"{format_tokens(tokens=buffer.total_tokens)} tok · {format_duration(seconds=buffer.elapsed)}"
        head.truncate(max_width=max(4, width - visible_width(s=right) - 1), overflow="ellipsis")
        head.append(text=" " * max(1, width - visible_width(s=head.plain) - visible_width(s=right)))
        head.append(text=right, style="dim")
        lines = [head]
        prompt_lines = max(1, int(ui_for_render().get("subagent.prompt_lines", 2)))
        wrapped = wrap_words(text=buffer.prompt.strip(), width=width - 2)

        for line in wrapped[:prompt_lines]:
            lines.append(
                Text(text=f"  {clip_visible(s=line, width=max(0, width - 2))}", style="dim")
            )

        action = Text(text="  ")
        action.append_text(text=self.action_line())
        trail = self.emoji_trail(budget=width - visible_width(s=action.plain) - 1)

        if trail.plain:
            action.append(
                text=" "
                * max(1, width - visible_width(s=action.plain) - visible_width(s=trail.plain))
            )
            action.append_text(text=trail)

        lines.append(action)
        return lines

    def render_agent_row(self, *, width):
        """Build one stable compact task row"""
        buffer = self.buffer
        glyph, style = self.status_glyph()
        left = Text(text=f"{glyph} ", style=style)
        left.append(text=buffer.label or f"Sub{buffer.index + 1}", style=style)

        if buffer.role:
            left.append(text=f" · {buffer.role}", style="dim")

        if buffer.model_label:
            left.append(text=f"  {buffer.model_label}", style="dim")

        right = f"{format_tokens(tokens=buffer.total_tokens)} tok"

        if buffer.tool_events:
            right += f" · {len(buffer.tool_events)} tools"

        right += f" · {format_duration(seconds=buffer.elapsed)}"
        left.truncate(max_width=max(4, width - visible_width(s=right) - 1), overflow="ellipsis")
        left.append(text=" " * max(1, width - visible_width(s=left.plain) - visible_width(s=right)))
        left.append(text=right, style="dim")
        left.truncate(max_width=width, overflow="ellipsis")
        return left
