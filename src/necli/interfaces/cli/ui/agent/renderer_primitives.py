from rich.color import Color
from rich.console import Console, Group
from rich.segment import ControlType, Segment, Segments
from rich.text import Text
from wcwidth import iter_graphemes

from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.text_layout import visible_width


def limit_tool_output(
    *, rows: list, max_chars: int, hint: str, console: Console
) -> list:
    """Limit visible result characters while preserving rendered styles and controls"""
    segments = []
    remaining = max_chars

    for segment in console.render(renderable=Group(*rows)):
        if segment.control:
            segments.append(segment)
            continue

        visible_chars = len(segment.text.replace("\n", ""))

        if visible_chars > remaining:
            for index, character in enumerate(iterable=segment.text):
                if character == "\n":
                    continue

                if remaining == 0:
                    segments.append(Segment(text=segment.text[:index], style=segment.style))

                    if not segment.text[:index].endswith("\n"):
                        segments.append(Segment.line())

                    return [Segments(segments=segments), Text(text=hint, style=t(role="dim_text"))]

                remaining -= 1

        segments.append(segment)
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


def create_background_row(prefix: Text, text: Text, *, width: int, console: Console) -> Segments:
    """Build one row with background across the full width"""
    prefix_width = visible_width(s=prefix.plain)
    text = normalize_grapheme_styles(text=text, console=console)
    background = t(role="bg_thinking")
    rgb = Color.parse(color=background).get_truecolor()
    text.stylize(style=f"on {background}")
    row_width = prefix_width + max(1, width)
    row = Text()
    row.append_text(prefix)
    row.append_text(text)
    missing = max(0, row_width - prefix_width - visible_width(s=text.plain))

    if missing:
        row.append(" " * missing, style=f"on {background}")

    return Segments(
        [
            *row.render(console=console),
            Segment(
                f"\x1b[48;2;{rgb.red};{rgb.green};{rgb.blue}m\x1b[0K\x1b[0m",
                control=((ControlType.ERASE_IN_LINE, 0),),
            ),
            Segment.line(),
        ]
    )


def wrap_styled_text(text: Text, *, width: int, console: Console) -> list[Text]:
    """Wrap styled text without discarding content"""
    return list(text.wrap(console=console, width=max(1, width), overflow="fold", no_wrap=False))
