import asyncio
import re
import subprocess
from collections.abc import Awaitable, Callable

from necli.interfaces.cli.commands.activity_display import _refresh_status, _set_activity_status
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.ui.agent.shell_scope import ensure_static_blank
from necli.interfaces.cli.ui.agent.shell_scope import print_static as _static
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t


def _mentor_changed_files(*, working_dir: str) -> str:
    """Return changed file names and modified line ranges from the current diff"""
    try:
        result = subprocess.run(
            ["git", "diff", "--unified=0", "--no-ext-diff"],
            cwd=working_dir,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return ""

    lines: list[str] = []
    current_file = ""

    for line in result.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:]
        elif line.startswith("@@ ") and current_file:
            # Matches the added-line start and optional count in a unified diff hunk header
            match = re.search(r"\+(\d+)(?:,(\d+))?", line)

            if match is None:
                continue

            start = int(match.group(1))
            count = int(match.group(2) or "1")
            end = start + max(count - 1, 0)
            lines.append(f"{current_file}:{start}-{end}")

    return "\n".join(dict.fromkeys(lines))


def _clear_mentor(state: InteractiveState) -> None:
    """Remove the active mentor from state and the terminal"""
    if state.mentor_session is not None:
        # Disabling the mentor must stop an already running review, not only
        # hide its row. Otherwise an old FAIL verdict could resume the agent.
        if state.mentor_reviewing:
            state.mentor_session.cancel_active_review()
        state.mentor_session.reset()

    state.mentor = None
    state.mentor_view = None
    state.mentor_task = ""
    state.mentor_pending_messages.clear()
    state.mentor_files = ""
    state.mentor_final = ""

    shell = state.shell

    if shell is not None:
        shell.set_mentor(text="")


async def _evaluate_completed_mentor(
    state: InteractiveState,
    *,
    continue_work: Callable[..., Awaitable[bool]],
) -> None:
    """Review completed work, looping with the agent until the mentor accepts it"""
    mentor_task = state.mentor_task

    if not state.frontend_services.settings.get(key="mentor_enabled", default=False):
        return

    if state.mentor is None or not mentor_task or state.mentor_reviewing:
        return

    if state.agent_run.context.waiting_for_background:
        return

    state.mentor_reviewing = True
    max_rounds = int(state.frontend_services.settings.get(key="mentor_max_rounds", default=10))

    try:
        for _round in range(max_rounds):
            if (
                not state.frontend_services.settings.get(key="mentor_enabled", default=False)
                or state.mentor is None
                or state.agent_run.context.waiting_for_background
            ):
                return

            assistant_result = ""

            for message in reversed(state.session.messages):
                if message.role == "assistant":
                    assistant_result = message.content
                    break

            _set_activity_status(state=state, status="working")
            buffer = None

            if state.mentor_view is not None:
                buffer = state.mentor_view.begin_review()

            if state.mentor_session is None:
                if state.mentor_session_factory is None:
                    raise RuntimeError("Mentor session factory is not composed")
                state.mentor_session = state.mentor_session_factory(
                    mentor=state.mentor,
                    working_dir=state.workdir,
                    compress_history=state.frontend_maintenance.generate_compression,
                    context=state.agent_run.context,
                )

            try:
                evaluation = await state.mentor_session.review(
                    task=mentor_task,
                    assistant_result=assistant_result,
                    changed_files=_mentor_changed_files(working_dir=state.workdir),
                    buffer=buffer,
                )
            except asyncio.CancelledError:
                if state.mentor_view is not None:
                    state.mentor_view.set_error(error="Mentor review cancelled")
                return
            except Exception as exc:
                state.frontend_services.diagnostics.record(
                    level="error",
                    event_name="mentor.review_failed",
                    message="Mentor review failed",
                    values={"error": str(exc)},
                )

                if state.mentor_view is not None:
                    state.mentor_view.set_error(error=str(exc))

                ensure_static_blank()
                _static(
                    renderable=f"[{t(role='error')}]✗ {tr(key='mentor.review_failed', error=str(exc))}[/{t(role='error')}]"
                )
                ensure_static_blank()
                return

            # The user may disable mentoring while a review awaits its model
            # or external tool. Never apply a stale verdict to the main agent.
            if (
                not state.frontend_services.settings.get(key="mentor_enabled", default=False)
                or state.mentor is None
            ):
                return

            if state.mentor_view is not None:
                state.mentor_view.set_verdict(verdict=evaluation.verdict)

            if evaluation.verdict == "PASS":
                state.mentor_task = ""
                state.mentor_pending_messages.clear()

                if state.mentor_session is not None:
                    state.mentor_session.reset()

                _set_activity_status(state=state, status="done")
                return

            state.mentor_final = evaluation.report

            # The session compresses once before the next review. Compressing
            # here would pay for the same history twice on every FAIL.
            continued = await continue_work(state=state, evaluation=evaluation)

            if not continued:
                return

        state.frontend_services.diagnostics.record(
            level="warning",
            event_name="mentor.max_rounds",
            message="Mentor returned control after reaching the review limit",
            values={"max_rounds": max_rounds},
        )
    finally:
        state.mentor_reviewing = False
        _refresh_status(state=state)
