from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from prompt_toolkit.application import Application, run_in_terminal
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Point, Size
from prompt_toolkit.formatted_text import ANSI, to_formatted_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.containers import ScrollOffsets
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console
from rich.markdown import Markdown

from necli.application.agent.native_tool_stream import NativeCall
from necli.interfaces.cli.ui.agent.stream_blocks import _split_into_blocks


def make_answer(*, rows: int) -> str:
    """Build small answer blocks followed by one oversized Markdown table"""
    blocks = [
        "## Симуляция finish",
        'Сначала короткий абзац: JSON приходит фрагментами, включая \\"кавычки\\" и Unicode 世界',
        "- Первый небольшой элемент\n- Второй небольшой элемент\n- Третий небольшой элемент",
        "Теперь большая таблица. Во время стриминга используйте PageUp и PageDown",
        "| ID | Данные | Проверка |\n| --- | --- | --- |\n"
        + "\n".join(
            f"| ROW_{index:04d} | Строка {index}: данные 世界 с переносами при узком окне | VALUE_{index:04d} |"
            for index in range(1, rows + 1)
        ),
    ]
    return "\n\n".join(blocks)


class FinishSimulation:
    """Stream real finish argument previews into an isolated terminal prototype"""

    def __init__(self, *, rows: int, delay: float, chunk_size: int) -> None:
        """Initialize the source, renderer, scrolling state and keyboard controls"""
        self.answer = make_answer(rows=rows)
        self.payload = json.dumps(obj={"text": self.answer}, ensure_ascii=True)
        self.call = NativeCall(index=0, name="finish")
        self.delay = delay
        self.chunk_size = chunk_size
        self.preview = ""
        self.active = ""
        self.completed: list[str] = []
        self.follow = True
        self.offset = 0
        self.paused = False
        self.finished = False
        self.committed = False
        self.cache: tuple[str, int, list[list[tuple[str, str]]]] | None = None
        self.app: Application | None = None
        self.worker: asyncio.Task | None = None
        self.output_window = Window(
            content=FormattedTextControl(
                text=self.fragments,
                get_cursor_position=self.cursor_position,
                show_cursor=False,
            ),
            height=self.output_height,
            get_vertical_scroll=self.scroll_position,
            scroll_offsets=ScrollOffsets(top=0, bottom=0),
            allow_scroll_beyond_bottom=False,
            wrap_lines=False,
        )
        self.keys = KeyBindings()
        self.keys.add("pageup")(self.page_up)
        self.keys.add("pagedown")(self.page_down)
        self.keys.add("c-home")(self.first_page)
        self.keys.add("c-end")(self.last_page)
        self.keys.add(" ")(self.toggle_pause)
        self.keys.add("enter")(self.commit)
        self.keys.add("c-c")(self.quit)
        self.keys.add("c-q")(self.quit)
        self.keys.add("q")(self.quit)
        self.layout = Layout(
            container=HSplit(
                children=[
                    self.output_window,
                    Window(content=FormattedTextControl(text=self.status), height=1),
                ]
            ),
            focused_element=self.output_window,
        )

    def rendered_lines(self) -> list[list[tuple[str, str]]]:
        """Cache fully rendered Markdown at the actual terminal width"""
        width = 80

        if self.app is not None:
            width = max(1, self.app.output.get_size().columns)

        if self.cache is not None and self.cache[:2] == (self.active, width):
            return self.cache[2]

        stream = io.StringIO()
        console = Console(file=stream, width=width, force_terminal=True, color_system="truecolor")
        console.print(Markdown(markup=self.active), end="")
        fragments = to_formatted_text(value=ANSI(value=stream.getvalue().rstrip("\n")))
        lines: list[list[tuple[str, str]]] = [[]]

        for style, text in fragments:
            parts = text.split("\n")
            lines[-1].append((style, parts[0]))

            for part in parts[1:]:
                lines.append([(style, part)])

        self.cache = (self.active, width, lines)
        return lines

    def output_height(self) -> Dimension:
        """Prefer the content height while allowing the output window to shrink"""
        rows = len(self.rendered_lines())
        return Dimension(min=0, preferred=rows, max=rows)

    def viewport_height(self) -> int:
        """Return the current viewport budget after reserving the status row"""
        if self.app is None:
            return 23

        return max(0, self.app.output.get_size().rows - 1)

    def scroll_position(self, window: Window) -> int:
        """Clamp the requested offset against the newly rendered content height"""
        height = self.viewport_height()
        maximum = max(0, len(self.rendered_lines()) - height)

        if self.follow:
            self.offset = maximum
        else:
            self.offset = max(0, min(self.offset, maximum))

        return self.offset

    def cursor_position(self) -> Point:
        """Keep the virtual cursor in the selected viewport without showing it"""
        return Point(x=0, y=self.scroll_position(window=self.output_window))

    def fragments(self) -> list[tuple[str, str]]:
        """Join rendered rows for the native window scrolling implementation"""
        fragments: list[tuple[str, str]] = []

        for index, line in enumerate(self.rendered_lines()):
            if index:
                fragments.append(("", "\n"))

            fragments.extend(line)

        return fragments

    def status(self) -> str:
        """Show live state and scrolling controls without adding terminal rows"""
        state = "streaming"

        if self.paused:
            state = "paused"

        if self.finished:
            state = "finished: Enter saves to scrollback"

        if self.committed:
            state = "saved: terminal scrollback is available"

        position = self.scroll_position(window=self.output_window) + 1
        total = len(self.rendered_lines())
        return f"{state} | {position}/{total} | PgUp/PgDn Ctrl+Home/End | Space pause | Ctrl+Q exit"

    def page_up(self, event) -> None:
        """Pause automatic following and move one visible page upward"""
        self.scroll_position(window=self.output_window)
        self.follow = False
        self.offset = max(0, self.offset - max(1, self.viewport_height() - 1))
        event.app.invalidate()

    def page_down(self, event) -> None:
        """Move down and resume following when the last page is reached"""
        maximum = max(0, len(self.rendered_lines()) - self.viewport_height())
        self.offset = min(maximum, self.offset + max(1, self.viewport_height() - 1))
        self.follow = self.offset == maximum
        event.app.invalidate()

    def first_page(self, event) -> None:
        """Read the beginning of the active block without following new rows"""
        self.follow = False
        self.offset = 0
        event.app.invalidate()

    def last_page(self, event) -> None:
        """Return to the latest streamed rows and enable automatic following"""
        self.follow = True
        event.app.invalidate()

    def toggle_pause(self, event) -> None:
        """Pause incoming fragments so native terminal scrollback stays still"""
        self.paused = not self.paused
        event.app.invalidate()

    def commit(self, event) -> None:
        """Save the last block on demand so the finished table remains inspectable"""
        if self.finished and not self.committed:
            event.app.create_background_task(coroutine=self.commit_active())

    def quit(self, event) -> None:
        """Exit the simulation and let the application restore terminal modes"""
        event.app.exit()

    def print_block(self, *, text: str) -> None:
        """Print a complete block above the application into native scrollback"""
        console = Console(width=self.app.output.get_size().columns)
        console.print(Markdown(markup=text))
        console.print()

    async def commit_active(self) -> None:
        """Remove the dynamic copy before emitting the final table exactly once"""
        if self.committed:
            return

        self.committed = True
        text = self.active
        self.active = ""
        self.offset = 0
        self.follow = True
        await run_in_terminal(func=lambda: self.print_block(text=text))
        self.app.invalidate()

    async def stream(self) -> None:
        """Decode fragmented finish JSON and commit closed Markdown blocks"""
        for start in range(0, len(self.payload), self.chunk_size):
            while self.paused:
                await asyncio.sleep(delay=0.05)

            self.call.append_argument_fragment(piece=self.payload[start : start + self.chunk_size])
            self.preview = self.call.preview_text()
            blocks = _split_into_blocks(text=self.preview)
            closed = blocks[:-1]

            for block in closed[len(self.completed) :]:
                self.active = ""
                self.offset = 0
                self.follow = True
                await run_in_terminal(func=lambda block=block: self.print_block(text=block))
                self.completed.append(block)

            if blocks:
                self.active = blocks[-1]

            self.app.invalidate()
            await asyncio.sleep(delay=self.delay)

        assert self.preview == self.answer
        assert json.loads(s=self.call.arguments) == {"text": self.answer}
        self.finished = True
        self.app.invalidate()

    def start(self) -> None:
        """Attach streaming to application startup and retain task failures"""
        self.worker = self.app.create_background_task(coroutine=self.stream())

    async def run(self) -> None:
        """Run without alternate-screen or mouse capture to preserve terminal history"""
        print("Автономная симуляция, без API и изменений приложения")
        print("PageUp/PageDown: активная таблица. Ctrl+Home/Ctrl+End: начало/конец")
        print("Колесо / Shift+PageUp / Shift+PageDown: история вашего терминала")
        print("Space: пауза потока для чтения истории без новых перерисовок")
        print("После finish таблица остаётся активной. Enter переносит её в историю. Q / Ctrl+C: выход")
        print()
        self.app = Application(
            layout=self.layout,
            key_bindings=self.keys,
            full_screen=False,
            mouse_support=False,
            erase_when_done=False,
        )
        await self.app.run_async(pre_run=self.start)

        if self.worker.done() and not self.worker.cancelled():
            self.worker.result()


async def self_test() -> None:
    """Exercise real rendering, navigation, JSON fragments, resizing and final commit"""
    simulation = FinishSimulation(rows=160, delay=0, chunk_size=37)
    writes: list[str] = []
    simulation.print_block = lambda *, text: writes.append(text)
    size = Size(rows=24, columns=80)
    output = Vt100_Output(stdout=io.StringIO(), get_size=lambda: size, enable_cpr=False)

    with create_pipe_input() as pipe:
        app = Application(
            layout=simulation.layout,
            key_bindings=simulation.keys,
            input=pipe,
            output=output,
            full_screen=False,
            mouse_support=False,
        )
        simulation.app = app
        event = SimpleNamespace(app=app)

        with set_app(app=app):
            simulation.active = "Small block"
            app.renderer.render(app=app, layout=simulation.layout)
            assert simulation.output_window.render_info.vertical_scroll == 0
            assert simulation.output_window.render_info.window_height < size.rows - 1
            await simulation.stream()
            assert simulation.preview == simulation.answer
            assert writes == _split_into_blocks(text=simulation.answer)[:-1]
            assert len(simulation.rendered_lines()) > size.rows
            rendered = "\n".join("".join(text for _, text in line) for line in simulation.rendered_lines())
            assert "ROW_0001" in rendered
            assert "ROW_0160" in rendered
            simulation.toggle_pause(event=event)
            assert simulation.paused
            simulation.toggle_pause(event=event)
            assert not simulation.paused

            for size in [Size(rows=24, columns=80), Size(rows=12, columns=40), Size(rows=40, columns=120)]:
                app.render_counter += 1
                app.renderer.render(app=app, layout=simulation.layout)
                info = simulation.output_window.render_info
                assert info is not None
                assert info.window_height <= size.rows - 1
                assert info.vertical_scroll == max(0, info.content_height - info.window_height)
                assert info.last_visible_line() == info.content_height - 1
                simulation.page_up(event=event)
                previous = simulation.offset
                assert not simulation.follow
                app.render_counter += 1
                app.renderer.render(app=app, layout=simulation.layout)
                assert simulation.output_window.render_info.vertical_scroll == previous
                simulation.first_page(event=event)
                app.render_counter += 1
                app.renderer.render(app=app, layout=simulation.layout)
                assert simulation.output_window.render_info.first_visible_line() == 0
                simulation.page_down(event=event)
                assert simulation.offset > 0
                simulation.last_page(event=event)

            simulation.first_page(event=event)
            simulation.active += "\n| ROW_0161 | new data | VALUE_0161 |"
            app.render_counter += 1
            app.renderer.render(app=app, layout=simulation.layout)
            assert simulation.output_window.render_info.first_visible_line() == 0
            assert simulation.offset == 0
            simulation.last_page(event=event)
            app.render_counter += 1
            app.renderer.render(app=app, layout=simulation.layout)
            assert simulation.output_window.render_info.last_visible_line() == len(simulation.rendered_lines()) - 1
            table = simulation.active
            await simulation.commit_active()
            await simulation.commit_active()
            assert writes[-1] == table
            assert writes.count(table) == 1
            assert simulation.active == ""
            assert simulation.committed
            assert not app.full_screen
            assert not app.mouse_support()
            await app.cancel_and_wait_for_background_tasks()

    print("PASS: finish JSON, closed blocks, viewport following, navigation, resize, frozen position, single final commit")


def main() -> None:
    """Select the interactive demonstration or its automated rendering checks"""
    parser = argparse.ArgumentParser(description="Standalone finish streaming and terminal scrollback simulation")
    parser.add_argument("--rows", type=int, default=120, help="Number of table records")
    parser.add_argument("--delay", type=float, default=0.03, help="Seconds between argument fragments")
    parser.add_argument("--chunk-size", type=int, default=128, help="Characters per JSON fragment")
    parser.add_argument("--self-test", action="store_true", help="Run real renderer checks without a terminal")
    args = parser.parse_args()

    if args.rows < 1 or args.delay < 0 or args.chunk_size < 1:
        parser.error(message="rows and chunk-size must be positive, delay must be nonnegative")

    if args.self_test:
        asyncio.run(main=self_test())
    else:
        simulation = FinishSimulation(rows=args.rows, delay=args.delay, chunk_size=args.chunk_size)
        asyncio.run(main=simulation.run())


if __name__ == "__main__":
    main()
