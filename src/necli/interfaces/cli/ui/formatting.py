import re
from bisect import bisect_right
from collections.abc import Callable

from rich.color import Color

from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.constants import (
    BAR_EMPTY_END,
    BAR_EMPTY_START,
    BAR_FILLED_END,
    BAR_FILLED_START,
)

# Match a fenced block through its matching closing line or EOF, or an equal-length inline backtick pair
_CODE_RE = re.compile(
    r"^ {0,3}(?P<fence>`{3,}(?!`)(?![^\n]*`)|~{3,})(?P<label>[^\n]*)\n(?P<body>.*?)"
    r"(?:^ {0,3}(?P<close>(?P=fence))(?:(?<=`)`*|(?<=~)~*)[ \t]*$|\Z)"
    r"|(?<!`)(?P<span>`+)(?!`).+?(?<!`)(?P=span)(?!`)",
    re.MULTILINE | re.DOTALL,
)
# Match complete math spans after an even backslash run, consuming escaped characters as pairs inside them
_MATH_RE = re.compile(
    r"(?<!\\)(?P<escapes>(?:\\\\)*)(?:"
    r"\$\$(?P<display>(?:\\.|(?!\$\$)[^\\])+?)\$\$"
    r"|\\\[(?P<bracket>(?:(?!\\\])\\.|[^\\])+?)\\\]"
    r"|\\\((?P<paren>(?:(?!\\\))\\.|[^\\])+?)\\\)"
    r"|(?<!\$)\$(?![\s$])(?P<inline>(?:\\[^\n]|[^$\\\n])+?)(?<!\s)\$(?![\d$]))",
    re.DOTALL,
)


def latex_to_unicode(
    text: str, *, convert_fragment: Callable[[str], str] | None = None, markdown: bool = False
) -> str:
    """Convert delimited math and explicit math fences, leaving Markdown source examples intact"""
    if not any(marker in text for marker in ("$", r"\(", r"\[", "```", "~~~")):
        return text

    def convert(fragment: str, *, block: bool = False) -> str:
        """Protect the line and column layout of multiline output in Markdown"""
        if convert_fragment is None:
            raise RuntimeError("LaTeX rendering requires pylatexenc")

        value = convert_fragment(fragment.strip())

        if not markdown:
            return value

        if block or "\n" in value:
            # Match tilde runs at possible closing-fence positions within rendered math
            runs = re.findall(pattern=r"(?m)^ {0,3}(~+)[ \t]*$", string=value)
            fence = "~" * max(3, 1 + max(map(len, runs), default=0))
            return f"\n\n{fence}text\n{value}\n{fence}\n\n"

        if any(char in value for char in "*_\\`[]~|"):
            # Match consecutive backticks to choose a longer literal Markdown delimiter
            runs = re.findall(pattern=r"`+", string=value)
            delimiter = "`" * (1 + max(map(len, runs), default=0))

            if value.startswith("`") or value.endswith("`"):
                value = f" {value} "

            return f"{delimiter}{value}{delimiter}"

        return value

    def replace(match: re.Match) -> str:
        """Convert the content captured between a matching pair of delimiters"""
        return match["escapes"] + convert(fragment=match.group(match.lastindex))

    parts = []
    start = 0

    for code in _CODE_RE.finditer(text):
        parts.append(_MATH_RE.sub(replace, text[start:code.start()]))

        if code.group("close") and code.group("label").strip().lower() == "math":
            parts.append(convert(fragment=code.group("body"), block=True))
        else:
            parts.append(code.group())

        start = code.end()

    parts.append(_MATH_RE.sub(replace, text[start:]))
    return "".join(parts)


def escape_md_underscores(text: str) -> str:
    """Escape identifier underscores outside Markdown code spans

    Fenced and inline code content remains unchanged
    """

    if "_" not in text:
        return text

    # Match an underscore between word characters in prose outside code spans
    identifier = re.compile(r"(?<=\w)_(?=\w)")
    parts = []
    start = 0

    for code in _CODE_RE.finditer(text):
        parts.extend((identifier.sub(r"\\_", text[start:code.start()]), code.group()))
        start = code.end()

    parts.append(identifier.sub(r"\\_", text[start:]))
    return "".join(parts)


def format_size(size: int) -> str:
    """Format a byte count using compact binary units"""

    if size < 1024:
        return f"{size}B"

    # One mebibyte in bytes
    if size < 1024 * 1024:
        return f"{size / 1024:.1f}K"

    # One gibibyte in bytes
    if size < 1024 * 1024 * 1024:
        # Bytes per mebibyte
        return f"{size / (1024 * 1024):.1f}M"

    # Bytes per gibibyte
    return f"{size / (1024 * 1024 * 1024):.1f}G"


def format_tokens(n: int) -> str:
    """Format a token count using compact decimal units"""

    if n < 1000:
        return str(n)

    if n < 1_000_000:
        return f"{n / 1000:.1f}K"

    return f"{n / 1_000_000:.2f}M"


def format_cost(cost: float) -> str:
    """Format a monetary cost with scale-appropriate precision"""

    if cost < 0.001:
        return f"${cost:.6f}"

    if cost < 1:
        return f"${cost:.4f}"

    return f"${cost:.2f}"


def progress_bar(current: int, total: int, width: int | None = None) -> str:
    """Build a threshold-based context bar colored by its filled fraction"""
    settings = current_ui_settings()

    if width is None:
        width = settings.get(key="limits.progress_bar_width")

    width = max(int(width), 0)

    if total <= 0:
        ratio = 0.0
    else:
        ratio = max(0.0, min(current / total, 1.0))

    reached_thresholds = bisect_right(
        a=(0, 0.05, 0.10, 0.15, 0.30, 0.50, 0.65, 0.80, 0.90, 1.0),
        x=ratio,
    )
    filled = width * reached_thresholds // 10
    empty = width - filled

    if width > 0:
        blend = 2 * filled / width
    else:
        blend = 0.0

    if blend <= 1:
        start_role = "success"
        end_role = "warning"
    else:
        start_role = "warning"
        end_role = "error"
        blend -= 1

    start = Color.parse(color=settings.get(key=f"colors.{start_role}")).get_truecolor()
    end = Color.parse(color=settings.get(key=f"colors.{end_role}")).get_truecolor()
    red, green, blue = (
        round(start_channel + (end_channel - start_channel) * blend)
        for start_channel, end_channel in zip(start, end, strict=True)
    )
    filled_str = settings.get(key="symbols.progress_filled") * filled

    if filled:
        filled_str = f"\x1b[38;2;{red};{green};{blue}m{filled_str}\x1b[0m"

    empty_str = settings.get(key="symbols.progress_empty") * empty
    return (
        BAR_FILLED_START + filled_str + BAR_FILLED_END + BAR_EMPTY_START + empty_str + BAR_EMPTY_END
    )
