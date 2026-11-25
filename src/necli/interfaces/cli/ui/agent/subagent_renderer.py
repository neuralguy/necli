from rich.text import Text

from necli.interfaces.cli.ui.agent.tool_read_model import tool_title_arg
from necli.interfaces.cli.ui.configuration.i18n import format_duration
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.text_layout import clip_visible, visible_width
from necli.interfaces.shared.formatting import format_tokens


class ExecutionLineCache:
    """Cache a subagent's formatted log and its independently stable iterations.

    Keep only one width/theme layout. A new token normally changes the current
    iteration, not the many finished tool/response sections before it.
    """

    def __init__(self) -> None:
        self._layout_key = None
        self._snapshot_key = None
        self._lines: list[Text] | None = None
        self._sections: dict[int | None, tuple[object, list[Text]]] = {}

    def render(self, *, buffer, width: int, full: bool, wrap_text, argument_lines) -> list[Text]:
        settings = current_ui_settings()
        revision = getattr(settings, "appearance_revision", None)
        theme = revision() if callable(revision) else None
        layout_key = (id(buffer), width, full, id(settings), theme)
        if layout_key != self._layout_key:
            self._layout_key = layout_key
            self._snapshot_key = None
            self._sections.clear()
            self._lines = None

        # Archived buffers reconstructed from a session have revision=0;
        # callers must keep one instance for a stable, immutable archive.
        snapshot_key = (buffer.revision, buffer.iteration)
        if self._snapshot_key == snapshot_key and self._lines is not None:
            return self._lines

        lines = execution_lines(
            buffer=buffer, width=width, full=full, wrap_text=wrap_text,
            argument_lines=argument_lines,
            _sections=self._sections,
        )
        self._snapshot_key = snapshot_key
        self._lines = lines
        return lines


def tool_activity(*, call):
    """Derive a compact title and display marker for one tool call"""
    args = call.args
    hint = call.command

    if call.tool_name == "read":
        try:
            start = int(args.get("offset") or 0) + 1
            limit = int(args.get("limit") or 1000)
        except (TypeError, ValueError):
            hint = str(args.get("path", hint))
        else:
            end_line = start + limit - 1
            hint = f"{args.get('path', hint)}:{start}-{end_line}"
    elif call.tool_name == "grep":
        path = args.get("path") or "."
        pattern = args.get("pattern") or args.get("include") or ""

        if isinstance(pattern, list):
            pattern = ", ".join(pattern)

        hint = f"{path} /{pattern}/"
    elif call.tool_name == "shell":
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

                items.append(
                    clip_visible(
                        s=str(item),
                        width=ui_for_render().get(path="limits.subagent_hint_item_width"),
                    )
                )

            hint = ", ".join(items)

            if len(value) > 3:
                hint += ", …"
        elif value:
            hint = clip_visible(
                s=str(value),
                width=ui_for_render().get(path="limits.subagent_hint_width"),
            )

    emoji = ui_for_render().tool(name=call.tool_name)["emoji"]
    return hint, emoji


def execution_lines(*, buffer, width: int, full: bool = False, wrap_text, argument_lines, _sections=None):
    """Build compact or full execution history from a subagent read model"""
    width = max(20, width)
    settings = ui_for_render()
    # Resolve palette and text labels once, rather than checking TOML and
    # locale metadata thousands of times while formatting a large archive.
    colors: dict[str, str] = {}
    config: dict[str, object] = {}
    tools: dict[str, dict] = {}
    labels: dict[str, str] = {}

    def color(role: str) -> str:
        if role not in colors:
            colors[role] = t(role=role)
        return colors[role]

    def config_value(path: str):
        if path not in config:
            config[path] = settings.get(path=path)
        return config[path]

    def tool_info(name: str) -> dict:
        if name not in tools:
            tools[name] = settings.tool(name=name)
        return tools[name]

    def cached_label(key: str) -> str:
        if key not in labels:
            labels[key] = tr(key=key)
        return labels[key]

    indent = config_value("spacing.tool_task_indent")
    section_indent = config_value("spacing.tool_task_section_indent")
    detail_indent = config_value("spacing.tool_task_detail_indent")
    prompt_section = None

    if _sections is not None:
        prompt_section = _sections.get(None)

    if prompt_section is not None and prompt_section[0] == buffer.prompt:
        out = list(prompt_section[1])
    else:
        out = [Text(cached_label("subagent.task_title"), style=f"{config_value('styles.strong')} {color('accent')}")]
        out.extend(Text(f"{' ' * indent}{line}", style=color("fg_primary")) for line in wrap_text(text=buffer.prompt.strip() or cached_label("subagent.empty_prompt"), width=width))

        if _sections is not None:
            _sections[None] = (buffer.prompt, list(out))

    responses = dict(buffer.response_history)

    if buffer.streaming_text.strip():
        responses[buffer.iteration] = buffer.streaming_text

    events_by_iteration: dict[int, list] = {}
    for event in buffer.tool_events:
        events_by_iteration.setdefault(event.iteration, []).append(event)
    iterations = sorted(set(responses) | events_by_iteration.keys())
    used_iterations = set(iterations)

    for iteration in iterations:
        events = events_by_iteration.get(iteration, [])
        response = responses.get(iteration, "").strip()
        signature = None
        if _sections is not None:
            signature = (
                response, iteration == buffer.iteration,
                tuple((id(event), event.tool_name, event.status, event.command,
                       event.elapsed, event.emoji, event.output) for event in events),
            )
            if full:
                signature += (tuple((event.full_output, repr(event.arguments)) for event in events),)

            cached = _sections.get(iteration)
            if cached is not None and cached[0] == signature:
                out.extend(cached[1])
                continue
            previous = out
            out = []

        if response:
            out.append(Text(""))

            if iteration == buffer.iteration:
                out.append(Text(cached_label("subagent.response_title"), style=f"{config_value('styles.strong')} {color('accent')}"))
                response_style = color("fg_primary")
            else:
                response_style = color("dim_text")

            out.extend(Text(f"{' ' * indent}{line}", style=response_style) for line in wrap_text(text=response, width=max(12, width - indent)))

        for event in events:
            if event.status == "done":
                mark = config_value("subagent.done_emoji")
                style = color("success")
            elif event.status == "error":
                mark = config_value("subagent.error_emoji")
                style = color("error")
            else:
                mark = config_value("symbols.pending")
                style = color("subagent")

            tool_display = tool_info(event.tool_name)
            label = str(tool_display.get("label") or event.tool_name)
            emoji = event.emoji or tool_display["emoji"]

            if full:
                out.append(Text(""))
                out.append(Text(f"{' ' * indent}{mark} {emoji} {label}", style=style))

                if event.command:
                    out.extend(Text(f"{' ' * section_indent}{line}", style=color("dim_text")) for line in wrap_text(text=event.command, width=max(12, width - section_indent)))

                arguments = []

                if event.arguments:
                    arguments = argument_lines(tool_name=event.tool_name, arguments=event.arguments)

                if arguments:
                    out.append(Text(f"{' ' * section_indent}{cached_label('subagent.arguments_title')}", style=f"{config_value('styles.strong')} {color('accent')}"))
                    out.extend(Text(f"{' ' * detail_indent}{line}", style=color("dim_text")) for line in arguments)

                if event.full_output:
                    out.append(Text(f"{' ' * section_indent}{cached_label('subagent.output_title')}", style=f"{config_value('styles.strong')} {color('accent')}"))
                    out.extend(Text(f"{' ' * detail_indent}{line}", style=color("fg_primary")) for line in wrap_text(text=event.full_output, width=max(12, width - detail_indent)))

                if event.status != "running":
                    out.append(Text(f"{' ' * section_indent}{format_duration(seconds=event.elapsed, decimal_seconds=True)}", style=config_value("styles.secondary")))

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

            detail_lines = [detail]

            if event.tool_name in ("read", "grep") and detail:
                if detail_budget < 8:
                    detail_budget = 0

                detail_lines = wrap_text(text=detail, width=max(8, detail_budget))

            if detail and detail_budget >= 4:
                detail_text = Text(text=detail_lines[0], style=color("dim_text"))
                detail_text.truncate(max_width=detail_budget, overflow="ellipsis")
                line.append(text="  ")
                line.append_text(text=detail_text)

            line.append(text=elapsed, style=config_value("styles.secondary"))
            line.truncate(max_width=width, overflow="ellipsis")
            out.append(line)

            if event.tool_name in ("read", "grep"):
                if detail_budget < 4:
                    detail_lines = wrap_text(text=detail, width=max(8, width - section_indent))
                    remaining_details = detail_lines
                else:
                    remaining_details = detail_lines[1:]

                out.extend(Text(text=f"{' ' * section_indent}{value}", style=color("dim_text")) for value in remaining_details)

        if _sections is not None:
            _sections[iteration] = (signature, out)
            section = out
            out = previous
            out.extend(section)

    if _sections is not None:
        for key in set(_sections) - used_iterations - {None}:
            del _sections[key]

    if buffer.error:
        out.append(Text(""))
        out.extend(Text(tr(key="subagent.error_label", detail=line), style=color("error")) for line in wrap_text(text=buffer.error, width=width))

    if len(out) <= 2:
        out.append(Text(f"  {tr(key='subagent.no_output')}", style=config_value("styles.secondary")))

    return out


class SubagentRenderer:
    """Render a subagent read model without copying its mutable execution facts"""

    def __init__(self, *, buffer):
        """Store the read model displayed by this renderer"""
        self.buffer = buffer

    def status_glyph(self):
        """Return the current status glyph and Rich style"""
        if self.buffer.status == "done":
            return ui_for_render().get(path="subagent.done_emoji"), f"{ui_for_render().get(path='styles.strong')} {t(role='success')}"

        if self.buffer.status == "waiting":
            return "◷", ui_for_render().get(path="styles.secondary")

        if self.buffer.status == "error":
            return ui_for_render().get(path="subagent.error_emoji"), f"{ui_for_render().get(path='styles.strong')} {t(role='error')}"

        return ui_for_render().get(path="symbols.pending"), ui_for_render().get(path="styles.secondary")

    def state_label(self) -> str:
        """Describe whether the worker is running, waiting, queued or finished"""
        if self.buffer.status == "waiting":
            return tr(key="subagent.waiting")

        if self.buffer.status == "queued":
            return tr(key="subagent.queued")

        if self.buffer.status == "done":
            return tr(key="subagent.done_label")

        if self.buffer.status == "error":
            return tr(key="common.error")

        if self.buffer.status == "stopping":
            return tr(key="subagent.stopping")

        return tr(key="subagent.running")

    def token_metrics(self):
        """Format cache, input, and output token counts"""
        buffer = self.buffer
        return f"{ui_for_render().get(path='symbols.cache_tokens')}{format_tokens(tokens=buffer.cache_read_tokens)} {ui_for_render().get(path='symbols.input_tokens')}{format_tokens(tokens=buffer.input_tokens - buffer.cache_read_tokens)} {ui_for_render().get(path='symbols.output_tokens')}{format_tokens(tokens=buffer.output_tokens)}"

    def head_left(self):
        """Build the detail heading from task identity and current status"""
        buffer = self.buffer
        glyph, style = self.status_glyph()
        text = Text(text=f"{glyph} ", style=style)
        text.append(text=buffer.label or tr(key="subagent.short_n", n=buffer.index + 1), style=style)

        for value in (buffer.phase, buffer.preset, buffer.role, buffer.model_label):
            if value:
                text.append(
                    text=f"{ui_for_render().get(path='symbols.separator')}{value}",
                    style=ui_for_render().get(path="styles.secondary"),
                )

        if buffer.depends_on:
            dependencies = ",".join(str(value) for value in buffer.depends_on)
            text.append(
                text=(
                    f"{ui_for_render().get(path='symbols.separator')}"
                    f"{ui_for_render().get(path='symbols.dependency')} {dependencies}"
                ),
                style=ui_for_render().get(path="styles.secondary"),
            )

        return text

    def action_line(self):
        """Build a current activity or completion summary"""
        buffer = self.buffer

        if buffer.status == "done":
            text = tr(key="subagent.iterations_count", n=buffer.iteration)

            if buffer.files_changed:
                text += f"{ui_for_render().get(path='symbols.separator')}{tr(key='subagent.files_count', n=buffer.files_changed)}"

            return Text(text=text, style=ui_for_render().get(path="styles.secondary"))

        if buffer.status == "error":
            return Text(
                text=(
                    tr(key="subagent.error_state", detail=clip_visible(s=buffer.error or tr(key='common.error'), width=ui_for_render().get(path='limits.subagent_error_width')))
                ),
                style=t(role="error"),
            )

        if buffer.status == "streaming":
            lines = buffer.streaming_text.count("\n") + 1
            return Text(text=tr(key="subagent.streaming_state", i=buffer.iteration + 1, n=lines), style=ui_for_render().get(path="styles.secondary"))

        if buffer.status == "tools" and buffer.tool_events:
            event = buffer.tool_events[-1]

            if event.status == "running":
                return Text(
                    text=(
                        tr(
                            key="subagent.tool_state",
                            i=buffer.iteration + 1,
                            icon=event.emoji or ui_for_render().tool(name=event.tool_name)["emoji"],
                            tool=event.tool_name,
                            command=clip_visible(s=event.command, width=ui_for_render().get(path='limits.subagent_command_width')),
                        )
                    ),
                    style=t(role="subagent"),
                )

        if buffer.status == "waiting":
            return Text(text=tr(key="subagent.waiting"), style=ui_for_render().get(path="styles.secondary"))

        if buffer.status == "queued":
            return Text(text=tr(key="subagent.queued"), style=ui_for_render().get(path="styles.secondary"))

        return Text(text=tr(key="subagent.starting"), style=ui_for_render().get(path="styles.secondary"))

    def emoji_trail(self, *, budget):
        """Build a bounded trail of recent tool result indicators"""
        text = Text()
        count = max(0, budget // 3)
        events = []

        if count:
            events = self.buffer.tool_events[-count:]

        if len(events) < len(self.buffer.tool_events):
            text.append(text=ui_for_render().get(path="symbols.ellipsis") + " ", style=ui_for_render().get(path="styles.secondary"))

        for event in events:
            if event.status == "done":
                glyph = ui_for_render().get(path="subagent.done_emoji")
                style = t(role="success")
            elif event.status == "error":
                glyph = ui_for_render().get(path="subagent.error_emoji")
                style = t(role="error")
            else:
                glyph = ui_for_render().get(path="symbols.pending")
                style = ui_for_render().get(path="styles.secondary")

            emoji = event.emoji or ui_for_render().tool(name=event.tool_name)["emoji"]
            text.append(text=f"{glyph}{emoji} ", style=style)

        return text

    def render_block(self, *, width, wrap_words):
        """Build the detailed status block for one task"""
        buffer = self.buffer
        head = self.head_left()
        right = (
            f"{format_tokens(tokens=buffer.total_tokens)} tok"
            f"{ui_for_render().get(path='symbols.separator')}"
            f"{format_duration(seconds=buffer.elapsed)}"
        )
        head.truncate(max_width=max(4, width - visible_width(s=right) - 1), overflow="ellipsis")
        head.append(text=" " * max(1, width - visible_width(s=head.plain) - visible_width(s=right)))
        head.append(text=right, style=ui_for_render().get(path="styles.secondary"))
        lines = [head]
        prompt_lines = max(1, int(ui_for_render().get(path="subagent.prompt_lines")))
        wrapped = wrap_words(text=buffer.prompt.strip(), width=width - 2, limit=prompt_lines)

        for line in wrapped:
            lines.append(Text(text=f"  {clip_visible(s=line, width=max(0, width - 2))}", style=ui_for_render().get(path="styles.secondary")))

        action = Text(text="  ")
        action.append_text(text=self.action_line())
        trail = self.emoji_trail(budget=width - visible_width(s=action.plain) - 1)

        if trail.plain:
            action.append(text=" " * max(1, width - visible_width(s=action.plain) - visible_width(s=trail.plain)))
            action.append_text(text=trail)

        lines.append(action)
        return lines

    def render_agent_row(self, *, width):
        """Build one stable compact task row"""
        buffer = self.buffer
        glyph, style = self.status_glyph()
        left = Text(text=f"{glyph} ", style=style)
        left.append(text=buffer.label or tr(key="subagent.short_n", n=buffer.index + 1), style=style)

        if buffer.role:
            left.append(text=f"{ui_for_render().get(path='symbols.separator')}{buffer.role}", style=ui_for_render().get(path="styles.secondary"))

        if buffer.model_label:
            left.append(text=f"  {buffer.model_label}", style=ui_for_render().get(path="styles.secondary"))

        right = f"{format_tokens(tokens=buffer.total_tokens)} tok"

        if buffer.tool_calls:
            right += f"{ui_for_render().get(path='symbols.separator')}{buffer.tool_calls}{ui_for_render().get(path='subagent.tools_emoji')}"

        right += f"{ui_for_render().get(path='symbols.separator')}{format_duration(seconds=buffer.elapsed)}"
        left.truncate(max_width=max(4, width - visible_width(s=right) - 1), overflow="ellipsis")
        left.append(text=" " * max(1, width - visible_width(s=left.plain) - visible_width(s=right)))
        left.append(text=right, style=ui_for_render().get(path="styles.secondary"))
        left.truncate(max_width=width, overflow="ellipsis")
        return left
