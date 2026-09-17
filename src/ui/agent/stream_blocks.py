"""Stream compact responses as completed Markdown blocks plus one live block

Constants:
    _BLOCK_ZONE - Names the shell dynamic zone used by the active response block
    _FENCE_RE - Matches Markdown code-fence delimiters
    _LIST_RE - Matches Markdown list-item starts

Classes:
    BlockStreamer - Emits completed Markdown blocks and maintains one active live block
        __init__ - Initializes block-stream state for a Rich console
        _print_block - Renders one completed block into scrollback
        _make_renderable - Builds the Rich renderable for a Markdown block
        _start_live - Attaches the active block to the shell dynamic area
        _tail_active - Clips a live block to the terminal's visual height
        _live_renderable - Builds the current active-block renderable
        _stop_live - Detaches the active dynamic block
        update - Processes a complete accumulated response buffer
        finalize - Emits the remaining active block and closes the stream
        reset - Clears state for a new compact response segment
        has_active - Reports whether a live or pending active block exists

Functions:
    _split_into_blocks - Splits accumulated Markdown into renderable block strings
"""

import re

from rich.console import Console, Group
from rich.text import Text

from config.logger import logger
from config.themes import t
from config.ui import ui
from ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from ui.agent.stream_view import _stream_max_lines
from ui.agent.tool_view import print_block
from ui.formatting import escape_md_underscores, latex_to_unicode
from ui.shell import get_shell

_BLOCK_ZONE = "block"

# Match a Markdown code-fence delimiter at the start of a line
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
# Match an unordered or numbered Markdown list-item marker
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")


def _split_into_blocks(text: str) -> list[str]:
    """Split accumulated Markdown into renderable block strings"""
    lines = text.split("\n")
    blocks: list[list[str]] = []
    current: list[str] = []
    in_fence = False

    def flush() -> None:
        """Move the current logical block into the completed block list"""
        nonlocal current

        if current:
            blocks.append(current)
            current = []

    for line in lines:
        if in_fence:
            current.append(line)

            if _FENCE_RE.match(line):
                in_fence = False
                flush()

            continue

        if _FENCE_RE.match(line):
            flush()
            current.append(line)
            in_fence = True
            continue

        if not line.strip():
            flush()
            continue

        # Match a Markdown ATX heading marker followed by whitespace
        heading = re.match(pattern=r"^#{1,6}\s", string=line)
        # Match a Markdown horizontal rule made from hyphens, asterisks, or underscores
        horizontal_rule = re.match(
            pattern=r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$",
            string=line,
        )

        if heading or horizontal_rule:
            flush()
            current.append(line)
            flush()
            continue

        current.append(line)

    flush()
    raw = ["\n".join(b) for b in blocks]
    merged: list[str] = []

    for b in raw:
        first = b.split("\n", 1)[0]

        if merged:
            prev_last = merged[-1].rsplit("\n", 1)[-1]
        else:
            prev_last = ""

        if merged and _LIST_RE.match(first) and _LIST_RE.match(prev_last):
            merged[-1] = merged[-1] + "\n\n" + b
        else:
            merged.append(b)

    return merged


class BlockStreamer:
    """Emit completed Markdown blocks and maintain one active live block"""

    def __init__(self, console: Console):
        """Initialize block-stream state for a Rich console"""
        self.console = console
        self._printed_blocks: int = 0
        self._emitted_blocks: list[str] = []
        self._active_text: str = ""
        self._live: bool = False
        self._done: bool = False
        self._emitted_any: bool = False

    def _print_block(self, block_text: str, is_first: bool) -> None:
        """Render one completed block into scrollback"""
        renderable = self._make_renderable(
            block_text=block_text,
            is_first=is_first,
        )

        with self.console.capture() as cap:
            self.console.print(renderable)

        body = "\n".join(ln.rstrip() for ln in cap.get().strip("\n").split("\n"))

        if not body:
            return

        block = Text.from_ansi(body)
        print_block(renderable=block)
        self._emitted_any = True

    def _make_renderable(self, block_text: str, is_first: bool = False):
        """Build the Rich renderable for a Markdown block"""

        if not block_text or not block_text.strip():
            return Text("")

        def _md(txt: str):
            """Render one normalized Markdown fragment"""
            txt = escape_md_underscores(text=latex_to_unicode(text=txt))

            try:
                return ResponseMarkdown(
                    txt,
                    code_theme="monokai",
                    inline_code_theme="monokai",
                )
            except (TypeError, ValueError) as exc:
                logger.debug(f"stream Markdown rendering failed: {exc}")
                return Text(txt)

        if is_first:
            block_text = latex_to_unicode(text=block_text)
            stripped = block_text.lstrip("\n").rstrip()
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

                return Group(header, _md(txt=rest))

            return Group(header, _md(txt=block_text))

        return _md(txt=block_text)

    def _start_live(self) -> None:
        """Attach the active block to the shell dynamic area"""
        if self._live:
            return

        if not self._active_text:
            return

        if not bool(ui.get("live_stream.compact_active_live", False)):
            return

        sh = get_shell()

        if sh is None:
            return

        sh.set_dynamic(key=_BLOCK_ZONE, renderable=self._live_renderable)
        self._live = True

    def _tail_active(self, text: str) -> str:
        """Clip a live block to the terminal's visual height"""
        if not text:
            return text

        max_lines = _stream_max_lines()
        width = max(1, self.console.width)
        lines = text.split("\n")
        visual = 0

        for ln in lines:
            visual += max(1, (len(ln) + width - 1) // width)

        if visual <= max_lines:
            return text

        tail: list[str] = []
        acc = 0

        for ln in reversed(lines):
            h = max(1, (len(ln) + width - 1) // width)

            if acc + h > max_lines and tail:
                break

            tail.append(ln)
            acc += h

        tail.reverse()
        result = "\n".join(tail)

        if acc > max_lines and len(tail) == 1:
            keep_chars = max_lines * width
            result = result[-keep_chars:]

        return result

    def _live_renderable(self):
        """Build the current active-block renderable"""
        active = self._tail_active(text=self._active_text)
        inner = self._make_renderable(
            block_text=active,
            is_first=self._printed_blocks == 0,
        )

        if not self._emitted_any:
            return inner

        return Group(Text(""), inner)

    def _stop_live(self) -> None:
        """Detach the active dynamic block"""
        if not self._live:
            return

        self._live = False

        sh = get_shell()

        if sh is not None:
            sh.clear_dynamic(key=_BLOCK_ZONE)

    def update(self, full_text: str) -> None:
        """Process a complete accumulated response buffer"""
        if self._done:
            return

        blocks = _split_into_blocks(text=full_text)

        if not blocks:
            return

        total = len(blocks)
        closed = blocks[: total - 1]
        new_closed = closed[len(self._emitted_blocks) :]

        if new_closed:
            self._stop_live()

            for block in new_closed:
                self._print_block(
                    block_text=block,
                    is_first=len(self._emitted_blocks) == 0,
                )
                self._emitted_blocks.append(block)

            self._printed_blocks = len(self._emitted_blocks)
            self._active_text = ""

        new_active = blocks[-1]

        if new_active != self._active_text:
            self._active_text = new_active

            if not self._live and self._active_text:
                self._start_live()

    def finalize(self) -> None:
        """Emit the remaining active block and close the stream"""
        if self._done:
            return

        self._stop_live()

        if self._active_text:
            self._print_block(
                block_text=self._active_text,
                is_first=self._printed_blocks == 0,
            )

        self._active_text = ""
        self._printed_blocks = 0
        self._emitted_blocks = []
        self._done = True
        self._emitted_any = False

    def reset(self) -> None:
        """Clear state for a new compact response segment"""
        self._stop_live()
        self._active_text = ""
        self._printed_blocks = 0
        self._emitted_blocks = []
        self._done = False
        self._emitted_any = False

    @property
    def has_active(self) -> bool:
        """Report whether a live or pending active block exists"""
        return self._live or bool(self._active_text)
