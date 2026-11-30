import asyncio
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from rich.text import Text

from necli.application.agent.context import get_current_context, set_current_context
from necli.application.agent.lifecycle_operations import partition_background_results
from necli.application.agent.requests import AgentRunRequest
from necli.application.attachment_context import append_attachment_context
from necli.core.models.agent import AgentMode, UserRequest
from necli.core.models.telegram import IncomingDocument
from necli.core.ports.events import CompositeEventSink
from necli.interfaces.cli.commands.activity_display import (
    _diagnose,
    _notify_turn_done,
    _refresh_status,
    _set_activity_status,
    _turn_paused_for_background,
)
from necli.interfaces.cli.commands.agent_presentation import create_run_presenter
from necli.interfaces.cli.commands.git_status import build_status_line
from necli.interfaces.cli.commands.helpers import _print_response_separator, _run_with_interrupt
from necli.interfaces.cli.commands.maintenance_tasks import (
    _apply_pending_round_compress,
    _maybe_auto_compress,
    _maybe_launch_recap,
    _schedule_recap_output,
)
from necli.interfaces.cli.commands.mentor import MentorEvaluation
from necli.interfaces.cli.commands.mentor_review import _evaluate_completed_mentor
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.configuration.themes import t as theme_color
from necli.interfaces.cli.ui.file_context import expand_at_references
from necli.interfaces.cli.ui.submissions import SUBMIT_BG_RESUME
from necli.interfaces.cli.ui.terminal_title import set_session_terminal_title
from necli.interfaces.shared.localization import Localization
from necli.interfaces.shared.telegram_documents import save_telegram_documents


async def _save_image_descriptions(*, state: InteractiveState) -> None:
    """Persist helper descriptions for every affected attachment in the active history"""
    api_sess = state.agent_run.conversation.session

    if api_sess is None:
        return

    descriptions_updated = False

    for message in state.session.active_messages:
        for attachment in message.attachments:
            if not attachment.get("is_image"):
                continue

            description = api_sess.image_description_cache.get(attachment.get("path", ""))

            if description and attachment.get("description") != description:
                attachment["description"] = description
                descriptions_updated = True

    if descriptions_updated:
        await asyncio.to_thread(state.frontend_services.sessions.save, session=state.session)


async def _run_turn(
    state: InteractiveState,
    texts: list[str],
    tg_bridge,
    from_telegram: bool = False,
    images: list[bytes] | None = None,
    documents: tuple[IncomingDocument, ...] = (),
) -> None:
    """Execute one queued user turn and present its output through active sinks"""
    await _apply_pending_round_compress(state=state)

    try:
        if state.mascot_hooks is not None:
            state.mascot_hooks.turn_started()
    except Exception as exc:
        _diagnose(state=state, level="debug", event_name="terminal.mascot_start_failed", message="Mascot start hook failed", error=exc)

    status = build_status_line(state=state)
    submitted_at = datetime.now().strftime("%H:%M:%S")

    input_prefix = ""

    if from_telegram:
        input_prefix = "📱 "

    user = "\n".join(texts)
    preview = user

    if not preview and documents:
        preview = ", ".join(document.name for document in documents)

    if user:
        for text in texts:
            state.prompt_input.echo_submitted(text=text, time_str=submitted_at, prefix=input_prefix)
    else:
        state.prompt_input.echo_submitted(text=preview, time_str=submitted_at, prefix=input_prefix)
    await asyncio.sleep(delay=0)

    if state.frontend_services.settings.get(key="mentor_enabled", default=False):
        if state.mentor_task:
            state.mentor_pending_messages.append(user)
            state.mentor_task = f"{state.mentor_task}\n\nAdditional user message:\n{user}"
        else:
            state.mentor_task = user

        if state.mentor_view is not None:
            state.mentor_view.set_task(state.mentor_task)

        shell = state.shell

        if shell is not None and state.mentor is not None:
            if state.mentor_view is None:
                open_fn = None
                status = "idle"
            else:
                open_fn = state.mentor_view.open
                status = state.mentor_view.status

            shell.set_mentor(text=state.mentor.model_label, open_fn=open_fn, status=status)

    _set_activity_status(state=state, status="working")
    state.msg_num += 1
    _maybe_launch_recap(state=state)

    if images:
        session_images = state.frontend_services.sessions.location(session=state.session, create=True) / "telegram_images"
        session_images.mkdir(parents=True, exist_ok=True)
        message_images = []

        for image in images:
            image_path = session_images / f"{uuid4()}.jpg"
            image_path.write_bytes(data=image)
            message_images.append(image_path)
    elif documents:
        message_images = []
    else:
        message_images = state.prompt_input.get_and_clear_images()

    if state.session.message_count == 0:
        state.frontend_services.sessions.rename(session=state.session, user_text=preview)

    attachments = []

    if message_images:
        session_images = state.frontend_services.sessions.location(session=state.session, create=True) / "clipboard_images"
        fixed_images = []

        for image_path in message_images:
            image_path = Path(image_path)
            candidate = session_images / image_path.name

            if not images and candidate.exists():
                fixed_images.append(candidate)
            else:
                fixed_images.append(image_path)

        message_images = fixed_images
        attachments = [
            {"path": str(image_path), "name": image_path.name, "mime": f"image/{image_path.suffix.lstrip('.').replace('jpg', 'jpeg')}", "is_image": True}
            for image_path in message_images
        ]

    if documents:
        uploaded, document_paths = save_telegram_documents(
            documents=documents,
            directory=state.frontend_services.sessions.location(session=state.session, create=True) / "telegram_images",
        )
        attachments.extend(uploaded)
        message_images.extend(document_paths)

    user_message = state.session.add_user_message(content=user, model=state.cur_model, attachments=attachments)

    try:
        set_session_terminal_title(session=state.session, localization=Localization(settings=state.frontend_services.settings), diagnostics=state.agent_run.runtime.diagnostics)
    except Exception as exc:
        _diagnose(state=state, level="debug", event_name="terminal.title_failed", message="Terminal title update failed", error=exc)

    try:
        # Startup owns the run and its PlanService.  A frontend must not
        # create a second planning service on an error/fallback path.
        context = state.agent_run.context
        set_current_context(context=context)
        state.projection.context = context
        state.projection.session = state.session
        state.projection.render_store.add_user(text=preview, status=status, time_str=submitted_at)
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.render_user_failed", message="Rendering user message failed", error=exc)

    _refresh_status(state=state)
    agent_message = append_attachment_context(text=user, attachments=attachments)
    runtime_events = []
    background_notifications = []

    if not state.agent_run.context.has_running_subagents() and state.agent_run.runtime.background.has_pending_finished():
        background_notice, background_notifications = partition_background_results(results=state.agent_run.runtime.background.drain(), context=state.agent_run.context)

        if background_notice:
            runtime_events.append(background_notice)

        state.background_resume_blocked = False

    _, file_context_block, _ = expand_at_references(text=user, working_dir=state.workdir, diagnostics=state.agent_run.runtime.diagnostics)

    if file_context_block:
        agent_message = file_context_block + "\n\n" + agent_message

    history_for_msg = None

    if state.pending_context:
        history_for_msg = state.pending_context
        state.pending_context = None

    is_cont = state.msg_num > 1
    presenter = create_run_presenter(state=state)
    sinks = [presenter]

    if tg_bridge is not None and tg_bridge.is_running:
        tg_bridge.begin_turn()
        await tg_bridge.begin_user_task(text=preview, session=state.session, message_id=user_message.id, model=state.agent_run.model)

        if state.telegram_events is None:
            raise RuntimeError("Telegram event presenter is not composed for this run")
        sinks.append(state.telegram_events())

    event_sink = CompositeEventSink(sinks=sinks)
    agent_run = state.agent_run

    if state.telegram_interactions is not None:
        if from_telegram:
            agent_run.interaction_port, agent_run.context.permission_policy = state.telegram_interactions()
        else:
            agent_run.interaction_port = state.interaction_port
            agent_run.context.permission_policy = state.permission_policy

    agent_run.replace_session(session=state.session)
    agent_run.mode = AgentMode(state.mode_state["mode"])
    agent_run.model = agent_run.model.__class__(
        provider_id=agent_run.model.provider_id,
        model_id=agent_run.model.model_id,
        display_name=state.cur_model,
    )
    coro = agent_run.execute(
        request=AgentRunRequest(
            request=UserRequest(text=agent_message, images=tuple(message_images or ())),
            is_continuation=is_cont,
            history=history_for_msg,
            runtime_events=tuple(runtime_events),
            background_notifications=background_notifications,
            event_sink=event_sink,
            file_delivery=tg_bridge,
        )
    )
    cancelled = False

    try:
        with use_cli_projection(projection=state.projection):
            state.last_elapsed, cancelled = await _run_with_interrupt(coroutine=coro, session=state.session, agent_context=agent_run.context, session_service=state.frontend_services.sessions, shell=state.shell, controller=state.interrupt_controller, diagnostics=state.agent_run.runtime.diagnostics, colors=lambda *, role: theme_color(role=role, settings=state.frontend_services.settings))

        if cancelled:
            state.background_resume_blocked = True
            _set_activity_status(state=state, status="idle")
        else:
            state.background_resume_blocked = not agent_run.context.waiting_for_background

            if agent_run.context.waiting_for_background:
                _set_activity_status(state=state, status="waiting")
            else:
                _set_activity_status(state=state, status="done")

        _notify_turn_done(elapsed=state.last_elapsed, state=state, cancelled=cancelled)

        if not cancelled:
            await _evaluate_completed_mentor(state=state, continue_work=_continue_mentor_work)

        if not cancelled and not state.background_resume_blocked and state.agent_run.runtime.background.has_pending_finished():
            shell = state.shell

            if shell is not None:
                shell.submissions.put_nowait(item=(SUBMIT_BG_RESUME, None))

        try:
            if state.mascot_hooks is not None:
                state.mascot_hooks.turn_done(cancelled=cancelled)
        except Exception as exc:
            _diagnose(state=state, level="debug", event_name="terminal.mascot_done_failed", message="Mascot done hook failed", error=exc)
    except Exception as exc:
        _set_activity_status(state=state, status="idle")
        _diagnose(state=state, level="error", event_name="terminal.turn_failed", message="Interactive turn failed", error=exc)

        if tg_bridge is not None:
            tg_bridge.report_turn_failure(error=exc)

        if state.shell is not None:
            state.shell.print_block(renderable=Text(f"Agent error: {type(exc).__name__}: {exc}", style=theme_color(role="error", settings=state.frontend_services.settings)))
    finally:
        if tg_bridge is not None and tg_bridge.is_running:
            await tg_bridge.end_turn(waiting=_turn_paused_for_background(agent_run=agent_run, cancelled=cancelled))

        await _save_image_descriptions(state=state)

    _print_response_separator(shell=state.shell)
    _schedule_recap_output(state=state)
    await _maybe_auto_compress(state=state)
    await _apply_pending_round_compress(state=state)
    _refresh_status(state=state)


async def _continue_mentor_work(state: InteractiveState, evaluation: MentorEvaluation) -> bool:
    """Continue the main agent with mentor findings"""
    mentor = state.mentor

    if mentor is None:
        return False

    from necli.application.prompts.runtime_events import format_runtime_event
    notice = format_runtime_event(
        "mentor_review",
        "Address every finding and continue working on the user task. "
        "Do not stop until the mentor accepts the result\n\n"
        f"User task:\n{state.mentor_task}\n\n{evaluation.report}",
    )
    state.session.add_runtime_event(content=notice, model=mentor.model_id)
    state.msg_num += 1
    presenter = create_run_presenter(state=state)
    sinks = [presenter]
    bridge = state.telegram_bridge

    if bridge is not None and bridge.is_running:
        bridge.begin_turn()
        if state.telegram_events is None:
            raise RuntimeError("Telegram event presenter is not composed for this run")
        sinks.append(state.telegram_events())

    event_sink = CompositeEventSink(sinks=sinks)
    agent_run = state.agent_run
    agent_run.replace_session(session=state.session)
    coroutine = agent_run.execute(request=AgentRunRequest(
        request=UserRequest(text=notice), is_continuation=True, user_initiated=False,
        event_sink=event_sink, file_delivery=bridge,
    ))
    cancelled = False

    try:
        with use_cli_projection(projection=state.projection):
            state.last_elapsed, cancelled = await _run_with_interrupt(coroutine=coroutine, session=state.session, agent_context=agent_run.context, session_service=state.frontend_services.sessions, shell=state.shell, controller=state.interrupt_controller, diagnostics=state.agent_run.runtime.diagnostics, colors=lambda *, role: theme_color(role=role, settings=state.frontend_services.settings))
    finally:
        if bridge is not None and bridge.is_running:
            await bridge.end_turn(waiting=_turn_paused_for_background(agent_run=agent_run, cancelled=cancelled))

        await _save_image_descriptions(state=state)

    if cancelled:
        state.background_resume_blocked = True
        return False

    state.background_resume_blocked = not agent_run.context.waiting_for_background
    return True


async def _resume_agent_for_background(state: InteractiveState) -> bool:
    """Run a continuation turn for newly completed background work"""
    if state.agent_run.context.has_running_subagents():
        return False

    state.agent_run.runtime.background.clear_finish_event()

    notice, background_notifications = partition_background_results(results=state.agent_run.runtime.background.drain(), context=state.agent_run.context)

    if not notice and not background_notifications:
        return False

    _set_activity_status(state=state, status="working")
    state.msg_num += 1


    try:
        set_session_terminal_title(session=state.session, localization=Localization(settings=state.frontend_services.settings), diagnostics=state.agent_run.runtime.diagnostics)
    except Exception as exc:
        _diagnose(state=state, level="debug", event_name="terminal.title_failed", message="Terminal title update failed", error=exc)

    try:
        agent_run = getattr(state, "agent_run", None)
        context = get_current_context()

        if agent_run is not None:
            context = agent_run.context

        if context is not None:
            set_current_context(context=context)
            state.projection.context = context
            state.projection.session = state.session
    except Exception as exc:
        _diagnose(state=state, level="debug", event_name="terminal.resume_render_failed", message="Background-resume render preparation failed", error=exc)

    presenter = create_run_presenter(state=state)
    sinks = [presenter]
    tg_bridge = state.telegram_bridge

    if tg_bridge is not None and tg_bridge.is_running:
        tg_bridge.begin_turn()
        if state.telegram_events is None:
            raise RuntimeError("Telegram event presenter is not composed for this run")
        sinks.append(state.telegram_events())

    event_sink = CompositeEventSink(sinks=sinks)
    agent_run = state.agent_run
    agent_run.replace_session(session=state.session)
    agent_run.mode = AgentMode(state.mode_state["mode"])
    coro = agent_run.execute(
        request=AgentRunRequest(
            request=UserRequest(text=""),
            runtime_events=(notice,) if notice else (),
            is_continuation=True,
            background_resume=True,
            background_notifications=background_notifications,
            event_sink=event_sink,
            file_delivery=tg_bridge,
        )
    )
    agent_context = agent_run.context
    cancelled = False
    resume_failed = False

    try:
        with use_cli_projection(projection=state.projection):
            state.last_elapsed, cancelled = await _run_with_interrupt(coroutine=coro, session=state.session, agent_context=agent_context, session_service=state.frontend_services.sessions, shell=state.shell, controller=state.interrupt_controller, diagnostics=state.agent_run.runtime.diagnostics, colors=lambda *, role: theme_color(role=role, settings=state.frontend_services.settings))

        if cancelled:
            state.background_resume_blocked = True
            _set_activity_status(state=state, status="idle")
        else:
            state.background_resume_blocked = not agent_run.context.waiting_for_background

            if agent_run.context.waiting_for_background:
                _set_activity_status(state=state, status="waiting")
            else:
                _set_activity_status(state=state, status="done")

        if not cancelled:
            await _evaluate_completed_mentor(state=state, continue_work=_continue_mentor_work)

        if not cancelled and not state.background_resume_blocked and state.agent_run.runtime.background.has_pending_finished():
            shell = state.shell

            if shell is not None:
                shell.submissions.put_nowait(item=(SUBMIT_BG_RESUME, None))
    except Exception as exc:
        resume_failed = True
        state.background_resume_blocked = True
        _diagnose(state=state, level="error", event_name="terminal.resume_failed", message="Background-resume turn failed", error=exc)

        if tg_bridge is not None:
            tg_bridge.report_turn_failure(error=exc)

        if state.shell is not None:
            state.shell.print_block(renderable=Text(f"Agent error: {type(exc).__name__}: {exc}", style=theme_color(role="error", settings=state.frontend_services.settings)))
        _set_activity_status(state=state, status="idle")
    finally:
        if tg_bridge is not None and tg_bridge.is_running:
            await tg_bridge.end_turn(waiting=_turn_paused_for_background(agent_run=agent_run, cancelled=cancelled or resume_failed))

        await _save_image_descriptions(state=state)

    return True
