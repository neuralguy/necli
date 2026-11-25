import re

from rich.console import Console, Group
from rich.text import Text

from necli.core.ports.diagnostics import DiagnosticSink
from necli.interfaces.cli.ui.configuration.themes import t
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings, ui_for_render
from necli.interfaces.cli.ui.agent.markdown import ResponseMarkdown, inline_md, is_markdown_block
from necli.interfaces.cli.ui.agent.projection_context import CliAgentProjection
from necli.interfaces.cli.ui.agent.stream_view import _stream_max_lines
from necli.interfaces.cli.ui.agent.tool_view import print_block
from necli.interfaces.cli.ui.formatting import escape_md_underscores, latex_to_unicode
from necli.interfaces.cli.ui.agent.shell_scope import get_shell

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

    def __init__(
        self,
        console: Console,
        *,
        diagnostics: DiagnosticSink | None = None,
        projection: CliAgentProjection | None = None,
    ):
        """Initialize block-stream state and its rendering dependencies"""
        self.console = console
        self.diagnostics = diagnostics
        self.projection = projection
        self._printed_blocks: int = 0
        self._emitted_blocks: list[str] = []
        self._active_text: str = ""
        self._live: bool = False
        self._done: bool = False
        self._emitted_any: bool = False
        self._source: str = ""
        self._parse_offset: int = 0
        self._live_cache: tuple[tuple, object] | None = None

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

        convert_fragment = None

        if self.projection is not None:
            convert_fragment = self.projection.latex_converter

        def _md(txt: str):
            """Render one normalized Markdown fragment"""
            txt = escape_md_underscores(text=latex_to_unicode(text=txt, convert_fragment=convert_fragment))

            try:
                return ResponseMarkdown(
                    txt,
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
            block_text = latex_to_unicode(text=block_text, convert_fragment=convert_fragment)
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
                header.append(Text.from_markup(inline_md(text=first_line)))

                if not rest:
                    return header

                return Group(header, _md(txt=rest))

            return Group(header, _md(txt=block_text))

        return _md(txt=block_text)

    def _start_live(self, *, force: bool = False) -> None:
        """Attach the active block to the shell dynamic area"""
        if self._live:
            return

        if not self._active_text:
            return

        if not force and not bool(ui_for_render().get(path="live_stream.compact_active_live")):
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
        """Reuse stable Markdown between animation frames and invalidate on theme changes."""
        settings = current_ui_settings()
        revision = getattr(settings, "appearance_revision", None)
        theme_revision = revision() if callable(revision) else None

        if self.projection is not None and self.projection.expanded_preview:
            active = self._active_text
        else:
            active = self._tail_active(text=self._active_text)

        key = (active, self._printed_blocks, self._emitted_any, self.console.width, id(settings), theme_revision)
        if theme_revision is not None and self._live_cache is not None and self._live_cache[0] == key:
            return self._live_cache[1]
        inner = self._make_renderable(
            block_text=active,
            is_first=self._printed_blocks == 0,
        )

        result = inner if not self._emitted_any else Group(Text(""), inner)
        self._live_cache = (key, result)
        return result

    def _stop_live(self) -> None:
        """Detach the active dynamic block"""
        if not self._live:
            return

        self._live = False

        sh = get_shell()

        if sh is not None:
            sh.clear_dynamic(key=_BLOCK_ZONE)

    def update(self, full_text: str, *, live: bool = False) -> None:
        """Process a complete accumulated response buffer"""
        if self._done:
            return

        if full_text == self._source:
            return

        # Previously emitted blocks never need parsing again. Keep the start
        # of the one unfinished block and scan only its growing suffix.
        incremental = self._parse_offset > 0 and full_text.startswith(self._source)
        suffix = full_text[self._parse_offset:] if incremental else full_text
        blocks = _split_into_blocks(text=suffix)
        self._source = full_text

        if not blocks:
            self._parse_offset = 0
            return

        closed = blocks[:-1]
        new_closed = closed if incremental else closed[len(self._emitted_blocks):]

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
        # Some Markdown list merges normalize blank separators. If the exact
        # block is not in the original source, fall back to full parsing.
        active_start = full_text.rfind(new_active)
        self._parse_offset = active_start if active_start >= 0 else 0

        if new_active != self._active_text:
            self._active_text = new_active

            if not self._live and self._active_text:
                self._start_live(force=live)
            elif live:
                sh = get_shell()

                if sh is not None:
                    sh.set_dynamic(key=_BLOCK_ZONE, renderable=self._live_renderable)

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
        self._source = ""
        self._parse_offset = 0
        self._live_cache = None
        self._done = True
        self._emitted_any = False

    def reset(self) -> None:
        """Clear state for a new compact response segment"""
        self._stop_live()
        self._active_text = ""
        self._printed_blocks = 0
        self._emitted_blocks = []
        self._source = ""
        self._parse_offset = 0
        self._live_cache = None
        self._done = False
        self._emitted_any = False

    @property
    def has_active(self) -> bool:
        """Report whether a live or pending active block exists"""
        return self._live or bool(self._active_text)
