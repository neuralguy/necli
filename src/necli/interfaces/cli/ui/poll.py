import asyncio
import math
import os
import re
import sys
import time
from dataclasses import dataclass

from rich.cells import cell_len
from rich.console import Console

from necli.interfaces.cli.ui._keyreader import drain_keys, raw_mode, wait_for_key
from necli.interfaces.cli.ui.agent.shell_scope import get_shell
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.legacy_read import ui_for_render
from necli.interfaces.cli.ui.configuration.themes import ansi_style, t
from necli.interfaces.cli.ui.menu import run_ui_sync
from necli.interfaces.cli.ui.overlay import Overlay
from necli.interfaces.cli.ui.overlays import (
    RESET,
    ask_text,
    clip,
    key_hints,
    more_note,
    pad,
    paint,
    row,
    scroll_window,
    spacer,
)
from necli.interfaces.cli.ui.text_layout import wrap_visible

_CANCELLED = "(отменено)"
_SKIPPED = "(пропущено)"
_POLL_TIMEOUT = 30.0


def _visual_line_count(rendered: str, width: int) -> int:
    """Count physical terminal rows used by rendered text"""
    total = 0

    for line in rendered.split("\n"):
        # Match ANSI SGR color and style sequences before measuring visible cells
        cells = cell_len(re.sub(pattern=r"\x1b\[[0-9;]*m", repl="", string=line))

        if cells:
            total += max(1, -(-cells // width))
        else:
            total += 1

    return total


def _get_term_width() -> int:
    """Return current terminal width with a headless fallback"""
    try:
        return os.get_terminal_size().columns
    except OSError:
        return 80


def _poll_hint(multiple: bool, remaining: int = 0, navigation: bool = False) -> str:
    """Format poll navigation hints"""
    if multiple:
        pairs = [("↑↓", tr(key="poll.hint_select")), ("space", tr(key="poll.hint_mark")), ("enter", tr(key="poll.hint_next")), ("esc", tr(key="poll.hint_cancel"))]
    else:
        pairs = [("↑↓", tr(key="poll.hint_select")), ("enter", tr(key="poll.hint_confirm")), ("esc", tr(key="poll.hint_cancel"))]

    if navigation:
        pairs.insert(0, ("←→", tr(key="poll.hint_questions")))

    if remaining > 0:
        pairs.append((f"{remaining}{tr(key='time.unit_s')}", tr(key="poll.hint_skip")))

    return key_hints(*pairs)


def _progress(step_info: str) -> str:
    """Render numeric poll-step progress"""
    # Match a numeric current-step and total-step pair separated by a slash
    m = re.search(r"(\d+)\s*/\s*(\d+)", step_info)

    if not m:
        return step_info

    done, total = int(m.group(1)), int(m.group(2))

    return f"{done}/{total}"


def _header(question: str, step_info: str, width: int) -> list[str]:
    """Render the poll question header"""
    title = tr(key="poll.question", progress=_progress(step_info=step_info) or "1/1")
    lines = [paint(text=title, role="muted"), ""]
    lines.extend(paint(text=line, role="accent", bold=True) for line in wrap_visible(text=question, width=width))
    lines.append("")
    return lines


def _checkbox(index: int, checked: set[int], enabled: bool) -> tuple[str, str]:
    """Return checkbox glyph and semantic role for one option"""
    if not enabled:
        return "", ""

    if index in checked:
        return ui_for_render().get(path="symbols.poll_checked"), "success"

    return ui_for_render().get(path="symbols.poll_unchecked"), ""


def _render_poll(
    question: str,
    options: list[str],
    selected: int,
    step_info: str = "",
    multiple: bool = False,
    checked: set[int] | None = None,
    checkbox_count: int | None = None,
    with_hint: bool = True,
    width: int = 0,
    budget: int = 0,
    remaining: int = 0,
) -> str:
    """Render poll content for overlay and headless modes"""
    if not width:
        width = _get_term_width()

    if checked is None:
        checked = set()

    if checkbox_count is None:
        n_plain = len(options)
    else:
        n_plain = checkbox_count

    card_width = max(5, min(width, 76))
    width = max(1, card_width - 4)
    lines = _header(question=question, step_info=step_info, width=width)

    if multiple:
        lines.insert(-1, paint(text=tr(key="poll.multiple"), role="muted"))

    service = len(options) - n_plain

    if budget and budget < len(lines) + n_plain + service + 3:
        lines = [line for line in lines if line]

    if budget:
        header_budget = max(1, budget - service - bool(service) - 3)
        lines = lines[:header_budget]
        body_budget = max(1, budget - len(lines) - service - bool(service) - 2)
    else:
        body_budget = len(options)

    start, end, above, below = scroll_window(
        total=n_plain,
        selected=min(selected, n_plain),
        budget=body_budget,
    )

    if above:
        lines.append(more_note(n=above, up=True))

    for i in range(start, end):
        mark, mark_role = _checkbox(index=i, checked=checked, enabled=multiple)
        lines.append(
            row(
                label=options[i],
                selected=(i == selected),
                width=width,
                mark=mark,
                mark_role=mark_role,
            )
        )

    if below:
        lines.append(more_note(n=below, up=False))

    if service:
        lines.append(spacer())

    for i in range(n_plain, len(options)):
        label = options[i]
        is_done = multiple and i == len(options) - 1
        hint = ""

        if is_done and multiple:
            if checked:
                hint = tr(key="poll.selected", n=len(checked))
            else:
                hint = tr(key="poll.none_selected")

        if is_done:
            mark = ui_for_render().get(path="symbols.done")
        else:
            mark = ui_for_render().get(path="menu_icons.add")

        if is_done and checked:
            mark_role = "success"
        else:
            mark_role = ""

        lines.append(
            row(
                label=label,
                hint=hint,
                selected=(i == selected),
                width=width,
                mark=mark,
                mark_role=mark_role,
                dim_label=True,
            )
        )

    border = paint(text="│", role="muted")
    framed = [paint(text="╭" + "─" * (card_width - 2) + "╮", role="muted")]

    for line in lines:
        framed.append(f"{border} {pad(s=clip(s=line, width=width), width=width)} {border}")

    framed.append(paint(text="╰" + "─" * (card_width - 2) + "╯", role="muted"))

    if with_hint:
        framed.append(spacer())
        framed.append(f"  {ansi_style(name='secondary')}{_poll_hint(multiple=multiple, remaining=remaining, navigation=bool(step_info))}{RESET}")

    return "\n".join(framed)


@dataclass(frozen=True)
class _QuestionNavigation:
    """Carry a question switch without treating it as an answer"""

    direction: int


class _PollOverlay(Overlay):
    """Present one interactive poll step"""

    top_margin_rows = 1

    def __init__(
        self, question: str, options: list[str], step_info: str = "", multiple: bool = False,
        navigation: bool = False,
    ) -> None:
        """Initialize question options and selection state"""
        super().__init__()
        self.question = question
        self.options = list(options)
        self.step_info = step_info
        self.multiple = multiple
        self.navigation = navigation
        self.selected = 0
        self.checked: set[int] = set()
        self._asking = False
        self._custom_task: asyncio.Task | None = None
        self._timeout_task: asyncio.Task | None = None
        self.time_left = 0
        self.timed_out = False

    @property
    def all_options(self) -> list[str]:
        """Build selectable options including service actions"""
        if self.multiple:
            tail = [tr(key="poll.custom"), tr(key="poll.done")]
        else:
            tail = [tr(key="poll.custom")]

        return self.options + tail

    def render(self, width: int) -> str:
        """Render one poll step within the available overlay budget"""
        if self.shell is None:
            raise RuntimeError("poll overlay is not attached to a shell")

        budget = self.shell.overlay_budget()
        return _render_poll(
            question=self.question,
            options=self.all_options,
            selected=self.selected,
            step_info=self.step_info,
            multiple=self.multiple,
            checked=self.checked,
            checkbox_count=len(self.options),
            with_hint=False,
            width=width,
            budget=budget,
        )

    def hint(self) -> str:
        """Return poll-specific key hints"""
        return _poll_hint(multiple=self.multiple, remaining=self.time_left, navigation=self.navigation)

    def version(self) -> tuple[int, int, tuple[int, ...], str, str, bool, bool]:
        """Return state used by the shell render cache"""
        return (
            self.selected,
            len(self.options),
            tuple(sorted(self.checked)),
            self.question,
            self.step_info,
            self.multiple,
            self._asking,
        )

    def _cancelled(self) -> str | list[str]:
        """Build the cancellation result for the selection mode"""
        if self.multiple:
            return [_CANCELLED]

        return _CANCELLED

    def _skipped(self) -> str | list[str]:
        """Build the inactivity skip result for the selection mode"""
        if self.multiple:
            return [_SKIPPED]

        return _SKIPPED

    def arm_timeout(self, timeout: float) -> None:
        """Arm the inactivity timer that skips the poll step"""
        self.cancel_timeout()
        self.time_left = math.ceil(timeout)
        self._timeout_task = asyncio.get_running_loop().create_task(self._countdown(delay=timeout))

    def cancel_timeout(self) -> None:
        """Stop the pending inactivity timer"""
        task = self._timeout_task
        self._timeout_task = None

        if task is not None and not task.done():
            task.cancel()

    def dismiss_timeout(self) -> None:
        """Drop the timer after the first user input"""
        if self._timeout_task is not None:
            self.cancel_timeout()
            self.time_left = 0
            self.invalidate()

    async def _countdown(self, delay: float) -> None:
        """Tick the visible countdown and skip the step on expiry"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay

        while True:
            remaining = deadline - loop.time()

            if remaining <= 0:
                break

            self.time_left = math.ceil(remaining)
            await asyncio.sleep(min(1.0, remaining))
            self.invalidate()

        self._timeout_task = None
        self.time_left = 0
        self.timed_out = True
        self.finish(result=self._skipped())

    def finish(self, result) -> None:
        """Cancel pending custom input before resolving the overlay"""
        self.cancel_timeout()
        task = self._custom_task

        if task is not None and not task.done():
            current = asyncio.current_task()

            if task is not current:
                task.cancel()

        super().finish(result)

    def handle_key(self, key: str, event) -> bool:
        """Handle poll navigation and activation keys"""
        if self._asking:
            return True

        self.dismiss_timeout()
        total = len(self.all_options)

        if self.navigation and key in ("left", "right"):
            direction = 1

            if key == "left":
                direction = -1

            self.finish(result=_QuestionNavigation(direction=direction))
        elif key in ("up", "k"):
            self.selected = (self.selected - 1) % total
        elif key in ("down", "j"):
            self.selected = (self.selected + 1) % total
        elif key in ("escape", "c-c", "q", "Q"):
            self.finish(result=self._cancelled())
        elif key in ("enter", "space", " "):
            self._activate(key=key)

        return True

    def _activate(self, key: str) -> None:
        """Activate the current poll selection"""
        n = len(self.options)

        if self.multiple and self.selected < n:
            if self.selected in self.checked:
                self.checked.discard(self.selected)
            else:
                self.checked.add(self.selected)

            return

        if key != "enter":
            return

        if self.selected == n:
            self._ask_custom()
            return

        if self.multiple and self.selected == n + 1:
            answers = [self.options[i] for i in sorted(self.checked)]
            self.finish(result=answers or [_SKIPPED])
            return

        self.finish(result=self.all_options[self.selected])

    def _ask_custom(self) -> None:
        """Start nested custom-answer input"""
        self._asking = True
        self.cancel_timeout()
        task = asyncio.get_running_loop().create_task(self._custom_answer())
        self._custom_task = task

        def clear_custom_task(done: asyncio.Task) -> None:
            """Clear the stored nested-input task after completion"""
            if self._custom_task is done:
                self._custom_task = None

        task.add_done_callback(clear_custom_task)

    async def _custom_answer(self) -> None:
        """Apply a nested custom answer to poll state"""
        try:
            raw_answer = await ask_text(label=f"{ui_for_render().get(path='tools.poll.emoji')} {self.question}", shell=self.shell, ui=self.shell.ui)

            if raw_answer is None:
                answer = None
            else:
                answer = raw_answer.strip()
        finally:
            self._asking = False

        if answer is None:
            self.invalidate()

            return

        if not self.multiple:
            if answer:
                self.options.append(answer)
                self.selected = len(self.options) - 1

            self.finish(result=answer or _SKIPPED)

            return

        if answer:
            self.options.append(answer)
            self.checked.add(len(self.options) - 1)

        self.selected = len(self.options) + 1
        self.invalidate()


async def _run_poll_step(
    question: str,
    options: list[str],
    step_info: str = "",
    multiple: bool = False,
    overlay: _PollOverlay | None = None,
    inactivity_timeout: bool = True,
) -> tuple[str | list[str] | _QuestionNavigation, bool]:
    """Run one poll step and report whether it timed out"""
    shell = get_shell()

    if shell is None:
        return _run_poll_step_legacy(
            question=question,
            options=options,
            step_info=step_info,
            multiple=multiple,
            state=overlay,
            inactivity_timeout=inactivity_timeout,
        )

    if overlay is None:
        overlay = _PollOverlay(
            question=question,
            options=options,
            step_info=step_info,
            multiple=multiple,
        )

    if inactivity_timeout:
        overlay.arm_timeout(timeout=_POLL_TIMEOUT)

    try:
        result = await shell.run_overlay(overlay=overlay)
    finally:
        overlay.cancel_timeout()

    if result is None:
        if multiple:
            return [_CANCELLED], False

        return _CANCELLED, False

    return result, overlay.timed_out


async def _run_poll(steps: list[dict]) -> list[dict[str, str]]:
    """Run validated poll steps and skip the rest after a timeout"""
    results: list[dict[str, str]] = []
    total = len(steps)
    states = [
        _PollOverlay(
            question=step["question"], options=step["options"],
            step_info=f"{index + 1}/{total}", multiple=step.get("multiple", False),
            navigation=total > 1,
        )
        for index, step in enumerate(steps)
    ]
    answers: dict[int, str] = {}
    index = 0
    interacted = False

    while index < total:
        step = steps[index]
        question = step["question"]

        answer, timed_out = await _run_poll_step(
            question=question, options=step["options"], step_info=states[index].step_info,
            multiple=step.get("multiple", False), overlay=states[index],
            inactivity_timeout=not interacted,
        )

        interacted = True

        if isinstance(answer, _QuestionNavigation):
            index = max(0, min(total - 1, index + answer.direction))
            continue

        if isinstance(answer, list):
            answer = ", ".join(answer)

        answers[index] = answer

        if timed_out:
            break

        remaining = [position for position in range(total) if position not in answers]

        if not remaining:
            break

        later = [position for position in remaining if position > index]

        if later:
            index = later[0]
        else:
            index = remaining[0]

    for position, step in enumerate(steps):
        results.append({"question": step["question"], "answer": answers.get(position, _SKIPPED)})

    return results


def run_poll_sync(steps: list[dict]) -> list[dict[str, str]]:
    """Bridge poll execution to the synchronous tool interface"""
    return run_ui_sync(coro=_run_poll(steps=steps), shell=get_shell())


def _clear_lines(n: int) -> None:
    """Clear previously rendered headless terminal rows"""
    for _ in range(n):
        sys.stdout.write("\033[A\033[2K")

    sys.stdout.write("\r")
    sys.stdout.flush()


def _input_custom_answer(question: str) -> str:
    """Read one custom answer in headless mode"""
    console = Console()
    console.print(f"  [bold {t(role='accent')}]? {question}[/]")
    console.print()

    sys.stdout.write(" " * ui_for_render().get(path="spacing.menu_indent") + paint(text=ui_for_render().get(path="symbols.input_cursor") + " ", role="accent", bold=True))
    sys.stdout.flush()

    try:
        answer = sys.stdin.readline()

        return answer.strip()
    except KeyboardInterrupt:
        return ""


def _run_poll_step_legacy(
    question: str,
    options: list[str],
    step_info: str = "",
    multiple: bool = False,
    state: _PollOverlay | None = None,
    inactivity_timeout: bool = True,
) -> tuple[str | list[str] | _QuestionNavigation, bool]:
    """Run one poll step without an active shell"""
    if not sys.stdin.isatty():
        if multiple:
            return [_SKIPPED], False

        return _SKIPPED, False

    if state is None:
        options = list(options)
    else:
        options = state.options

    if multiple:
        all_options = [*options, tr(key="poll.custom"), tr(key="poll.done")]
    else:
        all_options = [*options, tr(key="poll.custom")]

    selected = 0
    checked: set[int] = set()

    if state is not None:
        selected = state.selected
        checked = state.checked

    def draw(remaining: int = 0) -> int:
        """Render current headless poll state and return physical row count"""
        rendered = _render_poll(
            question=question,
            options=all_options,
            selected=selected,
            step_info=step_info,
            multiple=multiple,
            checked=checked,
            checkbox_count=len(options),
            remaining=remaining,
        )
        sys.stdout.write(rendered + "\n")
        sys.stdout.flush()
        return _visual_line_count(rendered=rendered, width=_get_term_width())

    deadline: float | None = None
    remaining = 0

    if inactivity_timeout:
        remaining = math.ceil(_POLL_TIMEOUT)
        deadline = time.monotonic() + _POLL_TIMEOUT

    line_count = draw(remaining=remaining)

    while True:
        if deadline is None:
            wait = None
        else:
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                _clear_lines(n=line_count)

                if multiple:
                    return [_SKIPPED], True

                return _SKIPPED, True

            wait = min(1.0, remaining)

        with raw_mode():
            key = ""

            try:
                if wait_for_key(timeout=wait):
                    key = drain_keys()

            except KeyboardInterrupt:
                key = "ctrl-c"

        if not key:
            if deadline is None:
                continue

            _clear_lines(n=line_count)
            line_count = draw(remaining=math.ceil(max(0.0, deadline - time.monotonic())))

            continue

        deadline = None
        _clear_lines(n=line_count)
        line_count = draw()

        if state is not None and state.navigation and key in ("left", "right"):
            state.selected = selected
            _clear_lines(n=line_count)
            direction = 1

            if key == "left":
                direction = -1

            return _QuestionNavigation(direction=direction), False
        elif key == "up":
            selected = (selected - 1) % len(all_options)
        elif key == "down":
            selected = (selected + 1) % len(all_options)
        elif multiple and key in (" ", "enter") and selected < len(options):
            if selected in checked:
                checked.remove(selected)
            else:
                checked.add(selected)
        elif key == "enter":
            _clear_lines(n=line_count)
            custom_index = len(options)
            done_index = len(options) + 1

            if selected == custom_index:
                answer = _input_custom_answer(question=question)
                term_width = _get_term_width()
                question_line = f"  ? {question}"
                input_rows = _visual_line_count(rendered=question_line, width=term_width) + 2
                _clear_lines(n=input_rows)

                if multiple:
                    if answer:
                        options.append(answer)
                        checked.add(len(options) - 1)

                    all_options = [*options, tr(key="poll.custom"), tr(key="poll.done")]
                    selected = len(options) + 1

                    if state is not None:
                        state.selected = selected

                    line_count = draw()
                    continue

                if state is not None and answer:
                    state.options.append(answer)
                    state.selected = len(state.options) - 1

                return answer or _SKIPPED, False

            if multiple and selected == done_index:
                answers = [options[i] for i in sorted(checked)]
                return answers or [_SKIPPED], False

            return all_options[selected], False
        elif key == "ctrl-c":
            _clear_lines(n=line_count)

            if multiple:
                return [_CANCELLED], False

            return _CANCELLED, False

        if state is not None:
            state.selected = selected

        _clear_lines(n=line_count)
        line_count = draw()
