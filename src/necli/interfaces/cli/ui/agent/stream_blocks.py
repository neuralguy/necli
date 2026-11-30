from __future__ import annotations

import re
import time
from dataclasses import dataclass

from rich.console import Console, Group
from rich.text import Text

from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from necli.interfaces.cli.ui.agent.projection_context import CliAgentProjection
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.agent.tool_view import print_block
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, ui_for_render
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.formatting import escape_md_underscores, latex_to_unicode
from necli.interfaces.cli.ui.rendering import RichBridge

_BLOCK_ZONE = "block"

# Match Markdown fences or a display delimiter at the beginning of a block, optionally followed by math
_FENCE_RE = re.compile(r" {0,3}(?:(`{3,}(?!`)(?![^\n]*`)|~{3,})|(\$\$|\\\[))")


def _ends_display(line: str, delimiter: str) -> bool:
    """Find an unescaped display closer without mistaking a matrix row break for one"""
    position = line.find(delimiter)

    while position >= 0:
        before = line[:position]

        if (position - len(before.rstrip("\\"))) % 2 == 0:
            return True

        position = line.find(delimiter, position + 1)

    return False
# Match an unordered or numbered Markdown list-item marker followed by whitespace
_LIST_RE = re.compile(r"\s*(?:[-*+]|\d+\.)\s+")
# Match an ATX heading or a line consisting of a horizontal rule with optional whitespace
_STANDALONE_RE = re.compile(r"#{1,6}\s|\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
# Find a non-whitespace character on a candidate blank line
_NON_SPACE_RE = re.compile(r"\S")


@dataclass(slots=True, eq=False)
class _BlockSpan:
    """Locate a block in the source, with separate spans for normalized list gaps"""

    start: int
    end: int
    origin: int
    first_list: bool = False
    last_list: bool = False
    previous: _BlockSpan | None = None

    def text(self, source: str) -> str:
        """Materialize the block only when it is rendered or emitted"""
        if self.previous is None:
            return source[self.start:self.end]

        parts = []
        span: _BlockSpan | None = self

        while span is not None:
            parts.append(source[span.start:span.end])
            span = span.previous

        return "\n\n".join(reversed(parts))


class _BlockParser:
    """Parse complete lines and preview the unfinished line without committing it"""

    def __init__(self) -> None:
        """Start before the first unprocessed line"""
        self.origin = 0
        self.line_start = 0
        self.fence_end = ""
        self.current: _BlockSpan | None = None
        self.pending: _BlockSpan | None = None

    def _flush(self, source: str, closed: list[_BlockSpan]) -> None:
        """Keep the last block pending so another list item can join it"""
        current = self.current

        if current is None:
            return

        pending = self.pending

        if pending is not None:
            if pending.last_list and current.first_list:
                if current.start == pending.end + 2 and source[pending.end:current.start] == "\n\n":
                    current = _BlockSpan(start=pending.start, end=current.end, last_list=current.last_list, previous=pending.previous, origin=pending.origin)
                else:
                    current = _BlockSpan(start=current.start, end=current.end, last_list=current.last_list, previous=pending, origin=pending.origin)
            else:
                closed.append(pending)

        self.pending = current
        self.current = None

    def _line(self, source: str, end: int, closed: list[_BlockSpan]) -> None:
        """Advance fence and block state for one source line"""
        start = self.line_start
        current = self.current

        if current is not None and self.fence_end:
            self.current = _BlockSpan(start=current.start, end=end, origin=current.origin)

            marker = source[start:end].strip()

            if self.fence_end[0] in "`~":
                closed_fence = marker.startswith(self.fence_end) and not marker.lstrip(self.fence_end[0])
            else:
                closed_fence = _ends_display(line=marker, delimiter=self.fence_end)

            if closed_fence:
                self.fence_end = ""
                self._flush(source=source, closed=closed)

            return

        fence = _FENCE_RE.match(source, start, end)

        if fence or _STANDALONE_RE.match(source, start, end):
            self._flush(source=source, closed=closed)
            self.current = _BlockSpan(start=start, end=end, origin=start)

            if fence is None:
                self._flush(source=source, closed=closed)
            elif fence[1]:
                self.fence_end = fence[1]
            else:
                closing = {"$$": "$$", r"\[": r"\]"}[fence[2]]

                if _ends_display(line=source[fence.end():end], delimiter=closing):
                    self._flush(source=source, closed=closed)
                else:
                    self.fence_end = closing

            return

        if not _NON_SPACE_RE.search(source, start, end):
            self._flush(source=source, closed=closed)
            return

        list_item = bool(_LIST_RE.match(source, start, end))

        if current is None:
            self.current = _BlockSpan(start=start, end=end, first_list=list_item, last_list=list_item, origin=start)
        else:
            self.current = _BlockSpan(start=current.start, end=end, first_list=current.first_list, last_list=list_item, origin=current.origin)

    def advance(self, source: str, from_offset: int) -> list[_BlockSpan]:
        """Consume only newly terminated lines"""
        closed: list[_BlockSpan] = []
        end = source.find("\n", from_offset)

        while end >= 0:
            self._line(source=source, end=end, closed=closed)
            self.line_start = end + 1
            end = source.find("\n", self.line_start)

        return closed

    def preview(self, source: str, closed: list[_BlockSpan]) -> _BlockSpan | None:
        """Apply the provisional line and restore the checkpoint before it"""
        checkpoint = self.current, self.pending, self.fence_end
        self._line(source=source, end=len(source), closed=closed)
        self._flush(source=source, closed=closed)
        active = self.pending
        self.current, self.pending, self.fence_end = checkpoint
        return active

    def discard_before(self, start: int) -> None:
        """Drop the checkpoint parts preceding the active block"""
        self.origin = start

        if self.pending is not None and self.pending.origin < start:
            self.pending = None

        if self.current is not None and self.current.origin < start:
            self.current = None
            self.fence_end = ""


class BlockStreamer:
    """Emit completed Markdown blocks and maintain one active live block"""

    def __init__(
        self,
        console: Console,
        *,
        diagnostics: DiagnosticSink | None = None,
        projection: CliAgentProjection | None = None,
    ):
        """Initialize block-stream state and its rendering dependencies"""
        self.console = console
        self._bridge = RichBridge()
        self.diagnostics = diagnostics
        self.projection = projection
        self._printed_blocks: int = 0
        self._emitted_blocks: list[str] = []
        self._active: tuple[str, _BlockSpan] | None = None
        self._live: bool = False
        self._done: bool = False
        self._emitted_any: bool = False
        self._source: str = ""
        self._parser = _BlockParser()
        self._live_cache: tuple[tuple, str] | None = None
        self._live_rendered_at = 0.0

    def _print_block(self, block_text: str, is_first: bool) -> None:
        """Render one completed block into scrollback"""
        if not block_text.strip():
            return

        print_block(
            renderable=self._make_renderable(
                block_text=block_text,
                is_first=is_first,
            ),
        )
        self._emitted_any = True

    def _make_renderable(self, block_text: str, is_first: bool = False):
        """Build the Rich renderable for a Markdown block"""

        if not block_text or not block_text.strip():
            return Text("")

        convert_fragment = None

        if self.projection is not None:
            convert_fragment = self.projection.latex_converter

        block_text = latex_to_unicode(text=block_text, convert_fragment=convert_fragment, markdown=True)

        def _md(txt: str):
            """Render one normalized Markdown fragment"""
            txt = escape_md_underscores(text=txt)

            try:
                return ResponseMarkdown(
                    markup=txt,
                    leading_list_space=False,
                )
            except (TypeError, ValueError) as exc:
                if self.diagnostics is not None:
                    self.diagnostics.record(
                        level="debug", event_name='ui.stream.markdown_render_failed',
                        message="Stream Markdown rendering failed",
                        values={"error": str(exc), "error_type": type(exc).__name__},
                    )
                return Text(txt)

        if is_first:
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
            header.append(ui_for_render().get(path="symbols.active") + " ", style=f"{ui_for_render().get(path='styles.strong')} {t(role='success')}")

            if first_line and not is_block:
                header.append_text(inline_md(text=first_line))

                if not rest:
                    return header

                return Group(header, _md(txt=rest))

            return Group(header, _md(txt=block_text))

        return _md(txt=block_text)

    def _start_live(self) -> None:
        """Attach the active block to the shell dynamic area"""
        if self._live:
            return

        if self._active is None:
            return

        sh = get_shell()

        if sh is None:
            return

        sh.set_dynamic(key=_BLOCK_ZONE, renderable=self._live_renderable)
        self._live = True

    def _live_renderable(self) -> str:
        """Throttle active Markdown rendering and refresh layout changes immediately"""
        settings = current_ui_settings()
        revision = getattr(settings, "appearance_revision", None)

        if callable(revision):
            theme_revision = revision()
        else:
            theme_revision = None

        now = time.monotonic()
        assert self._active is not None
        source, active = self._active
        key = (active, self._printed_blocks, self._emitted_any, self.console.width, id(settings), theme_revision)

        if theme_revision is not None and self._live_cache is not None:
            cached_key, cached_ansi = self._live_cache

            if cached_key == key:
                return cached_ansi

            if cached_key[1:] == key[1:] and now - self._live_rendered_at < 0.15:
                return cached_ansi

        inner = self._make_renderable(
            block_text=active.text(source=source),
            is_first=self._printed_blocks == 0,
        )

        if self._emitted_any:
            inner = Group(Text(""), inner)

        result = self._bridge.to_ansi(renderable=inner, width=self.console.width)
        self._live_cache = (key, result)
        self._live_rendered_at = time.monotonic()
        return result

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

        incremental = full_text.startswith(self._source)
        from_offset = len(self._source)

        if incremental and len(full_text) == from_offset:
            return

        if not incremental:
            self._parser = _BlockParser()
            from_offset = 0

        closed = self._parser.advance(source=full_text, from_offset=from_offset)
        active = self._parser.preview(source=full_text, closed=closed)
        self._source = full_text

        if active is None:
            return

        if not incremental or self._parser.origin == 0:
            closed = closed[len(self._emitted_blocks):]

        if active.origin > self._parser.origin:
            self._parser.discard_before(start=active.origin)

        if closed:
            self._stop_live()

            for span in closed:
                block = span.text(source=full_text)
                self._print_block(
                    block_text=block,
                    is_first=len(self._emitted_blocks) == 0,
                )
                self._emitted_blocks.append(block)

            self._printed_blocks = len(self._emitted_blocks)

        previous = self._active

        if closed or not incremental or previous is None or active.end != previous[1].end or active.start != previous[1].start:
            self._active = full_text, active

            if not self._live:
                self._start_live()
            else:
                sh = get_shell()

                if sh is not None:
                    sh.set_dynamic(key=_BLOCK_ZONE, renderable=self._live_renderable)

    def finalize(self) -> None:
        """Emit the remaining active block and close the stream"""
        if self._done:
            return

        self._stop_live()

        if self._active is not None:
            source, active = self._active
            self._print_block(
                block_text=active.text(source=source),
                is_first=self._printed_blocks == 0,
            )

        self._active = None
        self._printed_blocks = 0
        self._emitted_blocks = []
        self._source = ""
        self._parser = _BlockParser()
        self._live_cache = None
        self._done = True
        self._emitted_any = False

    def reset(self) -> None:
        """Clear state for a new compact response segment"""
        self._stop_live()
        self._active = None
        self._printed_blocks = 0
        self._emitted_blocks = []
        self._source = ""
        self._parser = _BlockParser()
        self._live_cache = None
        self._done = False
        self._emitted_any = False

    @property
    def has_active(self) -> bool:
        """Report whether a live or pending active block exists"""
        return self._active is not None
