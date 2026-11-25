from __future__ import annotations

import asyncio
import io
import re
import shutil
import sys
from collections.abc import Callable
from typing import Any

from prompt_toolkit.application import Application, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, VSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.styles import Style
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

# Match a CSI Select Graphic Rendition sequence: ESC, '[', digits and semicolons, then 'm'
_SGR_RE = re.compile(pattern=r"\x1b\[[0-9;]*m")


def ansi_rows(*, s: str) -> int:
    """Count terminal rows in an ANSI string"""
    s = s.rstrip("\n")

    if not s:
        return 0

    return s.count("\n") + 1


def _carry_sgr(*, text: str) -> str:
    """Return the graphic state left open at the end of the clipped-off rows"""
    active: list[str] = []

    for sequence in _SGR_RE.findall(text):
        params = sequence[2:-1]

        if params in ("", "0") or params.startswith("0;"):
            active = []
        else:
            active.append(sequence)

    return "".join(active)


def clip_ansi_tail(*, s: str, keep_rows: int) -> tuple[str, int]:
    """Keep the last terminal rows of an ANSI block and count the dropped rows"""
    rows = s.rstrip("\n").split("\n")

    if len(rows) <= keep_rows:
        return s, 0

    dropped = rows[: len(rows) - keep_rows]
    tail = "\n".join(rows[len(rows) - keep_rows :])
    carried = _carry_sgr(text="\n".join(dropped))

    if carried:
        tail = carried + tail

    return tail, len(dropped)


def render_ansi(*, renderable: Any, width: int) -> str:
    """Render one Rich object to ANSI text at the viewport width"""
    buf = io.StringIO()
    console = Console(
        file=buf,
        width=max(8, width),
        force_terminal=True,
        color_system="truecolor",
        soft_wrap=False,
        legacy_windows=False,
        highlight=False,
    )
    console.print(renderable, end="")
    return buf.getvalue()


def _build_table(*, rows: list[list[str]], title: str) -> Table:
    """Render the streamed rows as a bordered table"""
    table = Table(title=title, expand=True, border_style="blue")
    table.add_column(header="#", justify="right", style="dim")
    table.add_column(header="ключ", style="cyan")
    table.add_column(header="значение")
    table.add_column(header="статус", justify="center")

    for row in rows:
        table.add_row(*row)

    return table


def _table_rows(*, count: int) -> list[list[str]]:
    """Build deterministic sample rows for the streamed table"""
    rows: list[list[str]] = []

    for index in range(count):
        if index % 4 == 0:
            status = "готово"
        elif index % 4 == 1:
            status = "проверка"
        elif index % 4 == 2:
            status = "ожидание"
        else:
            status = "повтор"

        rows.append([str(index), f"ключ-{index:03d}", f"значение {index * 7 % 97:02d}", status])

    return rows


def _short_elements() -> list[tuple[list[str], Callable[[str], Any]]]:
    """Define the word-streamed elements that fit the viewport"""
    return [
        (
            "Элемент 1 — короткая строка, которая целиком помещается в экран".split(),
            lambda text: Text(text=text, style="green"),
        ),
        (
            "Элемент 2 — панель, которая тоже помещается в экран".split(),
            lambda text: Panel(renderable=text, title="второй элемент", border_style="cyan"),
        ),
        (
            "Элемент 3 — последняя строка перед большой таблицей".split(),
            lambda text: Text(text=text, style="magenta"),
        ),
    ]


class ViewportSimulator:
    """Stream short elements and an oversized table through a tail-following viewport"""

    def __init__(self) -> None:
        """Initialize stream state without starting the application"""
        self.app: Application | None = None
        self.buffer = Buffer()
        self.term = Console(
            file=sys.__stdout__,
            force_terminal=True,
            color_system="truecolor",
            soft_wrap=False,
        )
        self._renderable: Any = None
        self._version = 0
        self._frame_cache: tuple[Any, str] | None = None
        self._restart = asyncio.Event()
        self._streaming = False
        self._phase = "старт"
        self._last_budget = 0
        self._last_total = 0
        self._last_visible = 0
        self._last_dropped = 0

    def _term_size(self) -> tuple[int, int]:
        """Return the live terminal dimensions"""
        app = self.app

        if app is not None:
            size = app.output.get_size()
            return size.columns, size.rows

        fallback = shutil.get_terminal_size(fallback=(80, 24))
        return fallback.columns, fallback.lines

    def _invalidate(self) -> None:
        """Request one application redraw"""
        if self.app is not None:
            self.app.invalidate()

    def _set_dynamic(self, *, renderable: Any) -> None:
        """Move one streamable into the dynamic zone and bump the frame version"""
        self._renderable = renderable
        self._version += 1
        self._invalidate()

    def _dynamic_frame(self) -> str:
        """Clip the dynamic zone to the viewport tail and record the row accounting"""
        columns, rows = self._term_size()
        key = (self._version, columns, rows)

        if self._frame_cache is not None and self._frame_cache[0] == key:
            return self._frame_cache[1]

        renderable = self._renderable

        if renderable is None:
            raw = ""
        else:
            raw = render_ansi(renderable=renderable, width=columns)

        total = ansi_rows(s=raw)
        # Three reserved rows: status, input, hint
        budget = max(0, rows - 3)
        self._last_budget = budget
        self._last_total = total

        if budget == 0:
            frame = ""
            visible = 0
            dropped = 0
        elif total <= budget:
            frame = raw
            visible = total
            dropped = 0
        elif budget >= 2:
            # One budget row is spent on the hidden-row indicator
            visible = budget - 1
            tail, dropped = clip_ansi_tail(s=raw, keep_rows=visible)
            indicator = f"\x1b[2m… ещё {dropped}\x1b[0m"
            frame = f"{indicator}\n{tail}"
        else:
            visible = 1
            frame, dropped = clip_ansi_tail(s=raw, keep_rows=visible)

        self._last_visible = visible
        self._last_dropped = dropped
        self._frame_cache = (key, frame)
        return frame

    def _status_fragments(self) -> list[tuple[str, str]]:
        """Compose the live row-accounting line under the dynamic zone"""
        return [
            (
                "class:status",
                f"{self._phase} · терминал {self._term_size()[1]} стр · бюджет {self._last_budget} · всего {self._last_total} · в окне {self._last_visible} · скрыто {self._last_dropped}",
            )
        ]

    def _hint_fragments(self) -> list[tuple[str, str]]:
        """Compose the always-visible control hints at the bottom edge"""
        return [
            (
                "class:status",
                "enter — сразу следующий цикл · ctrl+c — выход · колесо мыши или shift+pgup — прокрутка истории",
            )
        ]

    def _build_app(self) -> None:
        """Assemble the bottom-anchored application with its key bindings"""
        keys = KeyBindings()

        @keys.add("c-c")
        def exit_on_interrupt(event):
            """Leave the simulation"""
            event.app.exit()

        @keys.add("c-d")
        def exit_on_eof(event):
            """Leave the simulation"""
            event.app.exit()

        @keys.add("enter", eager=True)
        def restart_on_enter(event):
            """Queue an instant next cycle and clear the input line"""
            if not self._streaming:
                self._restart.set()

            self.buffer.reset()
            event.app.invalidate()

        dynamic_window = Window(
            content=FormattedTextControl(text=lambda: ANSI(value=self._dynamic_frame())),
            height=lambda: ansi_rows(s=self._dynamic_frame()),
            wrap_lines=False,
            dont_extend_height=True,
        )
        status_window = Window(content=FormattedTextControl(text=self._status_fragments), height=1, style="class:status")
        prompt_window = Window(content=FormattedTextControl(text=[("class:prompt", "» ")]), width=2, height=1)
        input_window = Window(content=BufferControl(buffer=self.buffer), wrap_lines=False, height=1)
        hint_window = Window(content=FormattedTextControl(text=self._hint_fragments), height=1, style="class:status")
        layout = Layout(
            container=HSplit(
                children=[
                    dynamic_window,
                    status_window,
                    VSplit(children=[prompt_window, input_window], height=1),
                    hint_window,
                ]
            )
        )
        layout.focus(input_window)

        self.app = Application(
            layout=layout,
            key_bindings=keys,
            style=Style.from_dict(style_dict={"status": "fg:#8a8a98", "prompt": "fg:#7aa2f7 bold"}),
        )

    async def _print_static(self, *, renderable: Any) -> None:
        """Print one finished element permanently into the terminal scrollback"""

        def write() -> None:
            """Write the captured renderable above the live frame"""
            self.term.print(renderable)
            self.term.print()

        await run_in_terminal(func=write)

    async def _clear_terminal(self) -> None:
        """Erase the visible screen and the accumulated scrollback history"""

        def write() -> None:
            """Write the screen and scrollback erase sequences"""
            sys.__stdout__.write("\x1b[2J\x1b[H\x1b[3J")
            sys.__stdout__.flush()

        await run_in_terminal(func=write)

    async def _stream_words(self, *, words: list[str], build: Callable[[str], Any]) -> None:
        """Stream one short element word by word through the dynamic zone"""
        partial = ""

        for word in words:
            if partial:
                partial = f"{partial} {word}"
            else:
                partial = word

            self._set_dynamic(renderable=build(partial))
            await asyncio.sleep(delay=0.03)

        await self._print_static(renderable=build(partial))
        self._set_dynamic(renderable=None)

    async def _stream_table(self, *, rows: list[list[str]], title: str, row_delay: float) -> None:
        """Stream table rows into the dynamic zone with a tail-following viewport"""
        shown: list[list[str]] = []

        for row in rows:
            shown.append(row)
            self._set_dynamic(renderable=_build_table(rows=shown, title=title))
            await asyncio.sleep(delay=row_delay)

        await self._print_static(renderable=_build_table(rows=shown, title=title))
        self._set_dynamic(renderable=None)

    async def _run_stream(self) -> None:
        """Play the streaming scenario from short elements to the oversized table"""
        self._streaming = True
        self._phase = "короткие элементы"

        for words, build in _short_elements():
            await self._stream_words(words=words, build=build)

        self._phase = "большая таблица"
        await self._stream_table(rows=_table_rows(count=60), title="Большая таблица — больше экрана", row_delay=0.06)

        self._phase = "готово · цикл повторяется"
        self._streaming = False

    async def _hold_finished_frame(self) -> None:
        """Hold the finished frame briefly unless an instant next cycle is queued"""
        try:
            await asyncio.wait_for(self._restart.wait(), 2.0)
        except asyncio.TimeoutError:
            return

        self._restart.clear()

    async def _supervise(self) -> None:
        """Run endless stream cycles with a terminal clear between them"""
        while True:
            await self._run_stream()
            await self._hold_finished_frame()
            await self._clear_terminal()

    async def _ticker(self) -> None:
        """Invalidate the application on a steady animation clock"""
        while True:
            await asyncio.sleep(delay=0.2)
            self._invalidate()

    def _start_background_tasks(self) -> None:
        """Spawn the supervisor and the ticker inside the application context"""
        self.app.create_background_task(coroutine=self._supervise())
        self.app.create_background_task(coroutine=self._ticker())

    async def run(self) -> None:
        """Start the application and keep it running until the user exits"""
        self._build_app()
        await self.app.run_async(pre_run=self._start_background_tasks)


def main() -> None:
    """Run the streaming viewport simulation until the user exits"""
    simulator = ViewportSimulator()
    asyncio.run(simulator.run())


if __name__ == "__main__":
    main()
