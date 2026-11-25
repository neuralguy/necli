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


def _latex_fragment_to_unicode(
    latex: str, *, convert_fragment: Callable[[str], str] | None
) -> str:
    """Delegate mathematical rendering to the composed optional adapter."""
    if convert_fragment is None:
        raise RuntimeError("LaTeX rendering requires pylatexenc")
    return convert_fragment(latex)


# Matches fenced blocks labeled latex or math and captures their body
_LATEX_FENCE_RE = re.compile(
    r"(?:```|~~~)(?:latex|math)\s*\n(.*?)(?:```|~~~)",
    re.DOTALL | re.IGNORECASE,
)


def latex_to_unicode(
    text: str, *, convert_fragment: Callable[[str], str] | None = None
) -> str:
    """Replace supported LaTeX math expressions with Unicode equivalents

    Handles $...$, $$...$$, \\[...\\], \\(...\\) and ```latex/```math fenced blocks
    Regular code blocks are preserved as-is
    """

    if (
        "$" not in text
        and "\\(" not in text
        and "\\[" not in text
        and not _LATEX_FENCE_RE.search(text)
    ):
        return text

    def _replace_fence(m: re.Match) -> str:
        """Convert the body captured from a labeled math fence"""
        return _latex_fragment_to_unicode(latex=m.group(1).strip(), convert_fragment=convert_fragment)

    result = _LATEX_FENCE_RE.sub(_replace_fence, text)

    def _unwrap_bare_fence(m: re.Match) -> str:
        """Return display math captured from an unlabeled fence"""
        return m.group(1).strip()

    # Match an unlabeled fenced block whose body consists of one display-math block
    result = re.sub(
        pattern=r"(?:```|~~~)\s*\n(\s*\$\$.*?\$\$\s*)\n(?:```|~~~)",
        repl=_unwrap_bare_fence,
        string=result,
        flags=re.DOTALL,
    )

    code_blocks: list[str] = []

    def _save_code(m: re.Match) -> str:
        """Replace a code span with a temporary placeholder and retain its text"""
        code_blocks.append(m.group(0))
        return f"\x00CODE{len(code_blocks) - 1}\x00"

    # Matches fenced code spans so their contents remain untouched during math conversion
    protected = re.sub(r"(?:```|~~~).*?(?:```|~~~)", _save_code, result, flags=re.DOTALL)
    # Matches inline code spans so their contents remain untouched during math conversion
    protected = re.sub(r"`[^`]+`", _save_code, protected)

    def _replace_match(m: re.Match) -> str:
        """Convert a bracketed or parenthesized LaTeX match"""
        latex = m.group(1)

        if m.lastindex and m.lastindex >= 2:
            latex = m.group(1) or m.group(2)

        if latex is None:
            return m.group(0)

        return _latex_fragment_to_unicode(latex=latex.strip(), convert_fragment=convert_fragment)

    def _replace_dollar(m: re.Match) -> str:
        """Convert a dollar-delimited LaTeX match"""
        return _latex_fragment_to_unicode(latex=m.group(1).strip(), convert_fragment=convert_fragment)

    # Match display math enclosed by paired double-dollar delimiters
    protected = re.sub(
        pattern=r"\$\$(.*?)\$\$",
        repl=_replace_dollar,
        string=protected,
        flags=re.DOTALL,
    )
    # Match inline dollar math with non-whitespace, non-numeric content while excluding common currency text
    protected = re.sub(
        pattern=r"(?<!\\)\$(?![\s\d])(.+?)(?<!\s)(?<!\\)\$(?!\d)",
        repl=_replace_dollar,
        string=protected,
    )
    # Match LaTeX math enclosed by either bracket or parenthesis delimiters
    protected = re.sub(
        pattern=r"\\\[(.*?)\\\]|\\\((.*?)\\\)",
        repl=_replace_match,
        string=protected,
        flags=re.DOTALL,
    )

    for i, block in enumerate(code_blocks):
        protected = protected.replace(f"\x00CODE{i}\x00", block)

    return protected


def escape_md_underscores(text: str) -> str:
    """Escape identifier underscores outside Markdown code spans

    Fenced and inline code content remains unchanged
    """

    if "_" not in text:
        return text

    saved: list[str] = []

    def _save(m: re.Match) -> str:
        """Replace a protected code span with a temporary placeholder"""
        saved.append(m.group(0))
        return f"\x00U{len(saved) - 1}\x00"

    # Matches fenced Markdown code spans so underscores inside them stay unchanged
    protected = re.sub(r"(?:```|~~~).*?(?:```|~~~)", _save, text, flags=re.DOTALL)
    # Matches one-line inline Markdown code spans so underscores inside them stay unchanged
    protected = re.sub(r"`[^`\n]+`", _save, protected)

    # Matches underscores surrounded by word characters, which identifies identifier separators rather than Markdown structure
    protected = re.sub(r"(?<=\w)_(?=\w)", "\\_", protected)

    for i, block in enumerate(saved):
        protected = protected.replace(f"\x00U{i}\x00", block)

    return protected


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
