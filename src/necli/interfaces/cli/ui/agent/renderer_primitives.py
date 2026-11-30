from dataclasses import dataclass

from rich.color import Color
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.segment import ControlType, Segment, Segments
from rich.text import Text
from wcwidth import iter_graphemes

from necli.interfaces.cli.ui.configuration.i18n import t as i18n
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.text_layout import visible_width
from necli.interfaces.cli.ui.text_styles import styled_count_text


def tool_summary_prefix(*, marker: str, indent: int, gap: int) -> str:
    """Format a summary marker using the theme's spacing"""
    return f"{' ' * indent}{marker.rstrip()}{' ' * gap}"


@dataclass
class HiddenLines:
    """Render the number of lines omitted from a compact tool result"""

    count: int

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        """Render the localized expansion hint with its hidden-line count"""
        yield from console.render(
            renderable=styled_count_text(
                message=i18n(key="compact.more_lines", n=self.count),
                n=self.count,
                prefix="        ",
                base_style=t(role="dim_text"),
                number_style=t(role="info"),
            ),
            options=options,
        )


def limit_tool_output(*, rows: list, max_chars: int, console: Console) -> list:
    """Limit visible characters and count omitted wrapped rows and source lines"""
    content = []
    hidden_lines = 0

    for row in rows:
        if isinstance(row, HiddenLines):
            hidden_lines += row.count
        else:
            content.append(row)

    lines = list(Segment.split_lines(segments=console.render(renderable=Group(*content))))
    segments = []
    remaining = max_chars

    for index, line in enumerate(iterable=lines):
        visible_chars = sum(len(segment.text) for segment in line if not segment.control)

        if visible_chars > remaining:
            if remaining:
                for segment in line:
                    if segment.control:
                        segments.append(segment)
                        continue

                    segments.append(Segment(text=segment.text[:remaining], style=segment.style))
                    remaining -= min(remaining, len(segment.text))

                    if remaining == 0:
                        break

                segments.append(Segment.line())

            return [
                Segments(segments=segments),
                HiddenLines(count=hidden_lines + len(lines) - index),
            ]

        segments.extend(line)
        segments.append(Segment.line())
        remaining -= visible_chars

    return rows


def normalize_grapheme_styles(text: Text, *, console: Console) -> Text:
    """Apply one Rich style to each complete grapheme cluster"""
    normalized = Text()
    position = 0

    for grapheme in iter_graphemes(text.plain):
        normalized.append(grapheme, style=text.get_style_at_offset(console=console, offset=position))
        position += len(grapheme)

    return normalized


def create_background_row(
    prefix: Text, text: Text, *, width: int, console: Console, erase_to_end: bool = True,
) -> Segments:
    """Build a background-filled row with optional clearing to the terminal edge"""
    prefix_width = visible_width(s=prefix.plain)
    text = normalize_grapheme_styles(text=text, console=console)
    background = t(role="bg_thinking")
    text.stylize(style=f"on {background}")
    row_width = prefix_width + max(1, width)
    row = Text()
    row.append_text(prefix)
    row.append_text(text)
    missing = max(0, row_width - prefix_width - visible_width(s=text.plain))

    if missing:
        row.append(" " * missing, style=f"on {background}")

    segments = list(row.render(console=console))

    if erase_to_end:
        rgb = Color.parse(color=background).get_truecolor()
        segments.append(Segment(
            f"\x1b[48;2;{rgb.red};{rgb.green};{rgb.blue}m\x1b[0K\x1b[0m",
            control=((ControlType.ERASE_IN_LINE, 0),),
        ))

    segments.append(Segment.line())
    return Segments(segments=segments)


def wrap_styled_text(text: Text, *, width: int, console: Console) -> list[Text]:
    """Wrap styled text without discarding content"""
    return list(text.wrap(console=console, width=max(1, width), overflow="fold", no_wrap=False))
