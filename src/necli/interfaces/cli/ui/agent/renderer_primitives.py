from rich.console import Console
from rich.segment import Segment, Segments
from rich.text import Text
from wcwidth import iter_graphemes

from necli.interfaces.cli.ui.text_layout import visible_width


def normalize_grapheme_styles(text: Text, *, console: Console) -> Text:
    """Apply one Rich style to each complete grapheme cluster"""
    normalized = Text()
    position = 0

    for grapheme in iter_graphemes(text.plain):
        normalized.append(
            grapheme, style=text.get_style_at_offset(console=console, offset=position)
        )
        position += len(grapheme)

    return normalized


def create_background_row(prefix: Text, text: Text, *, width: int, console: Console) -> Segments:
    """Build one row with background across the full width"""
    prefix_width = visible_width(s=prefix.plain)
    text = normalize_grapheme_styles(text=text, console=console)
    text.stylize("on #25272b")
    row_width = prefix_width + max(1, width)
    row = Text()
    row.append_text(prefix)
    row.append_text(text)
    missing = max(0, row_width - prefix_width - visible_width(s=text.plain))

    if missing:
        row.append(" " * missing, style="on #25272b")

    return Segments(
        [
            *row.render(console=console),
            Segment("\x1b[48;2;37;39;43m\x1b[0K\x1b[0m", control=()),
            Segment.line(),
        ]
    )


def wrap_styled_text(text: Text, *, width: int, console: Console) -> list[Text]:
    """Wrap styled text without discarding content"""
    return list(text.wrap(console=console, width=max(1, width), overflow="fold", no_wrap=False))
