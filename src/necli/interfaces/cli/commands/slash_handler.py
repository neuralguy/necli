import asyncio
from contextlib import suppress
from traceback import format_exception
from typing import Literal

from rich.console import Console
from rich.markup import escape
from rich.text import Text

from necli.application.agent.lifecycle_operations import stop_background_subagent_tasks
from necli.core.models.agent import UserRequest
from necli.core.models.streaming import ModelRetryScheduled
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.interactive_lifecycle import LiveDelivery
from necli.application.agent.interactive_services import recorded_continuation
from necli.application.agent.main_lifecycle import start_working_round
from necli.application.agent.working import finish_working_round
from necli.application.history_mapper import restore_api_session_history
from necli.interfaces.cli.commands.helpers import (
    _build_welcome_panel,
    _print_response_separator,
    _run_with_interrupt,
)
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.commands.history_display import choose_history_start
from necli.interfaces.cli.commands.activity_display import _busy
from necli.interfaces.cli.commands.mentor_review import _clear_mentor
from necli.interfaces.cli.commands.definitions.contracts import SlashResult
from necli.interfaces.cli.ui.configuration.legacy_read import current_ui_settings
from necli.interfaces.cli.ui.configuration.themes import t
from necli.resources.prompts.session import REFLECT_PROMPT
from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.sessions.compression import CompressionService
from necli.interfaces.cli.ui.agent.mentor_view import MentorView
from necli.interfaces.cli.ui.agent.plan_view import reset_plan_panel
from necli.interfaces.cli.commands.agent_presentation import create_run_presenter, restore_session_plan
from necli.interfaces.cli.ui.agent.projection_context import use_cli_projection
from necli.interfaces.cli.ui.agent.replay import (
    clear_terminal,
    print_compressed_marker,
    print_session_history,
    print_session_history_async,
)
from necli.interfaces.cli.ui.shell import Shell
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.ui.terminal_title import set_session_terminal_title


def _diagnose(
    *, state: InteractiveState, level: str, event_name: str,
    message: str, error: Exception | None = None, **values: object,
) -> None:
    """Emit slash diagnostics through the terminal run that owns the action."""
    if error is not None:
        values.update(error=str(error), error_type=type(error).__name__, traceback="".join(format_exception(error)))
    state.frontend_services.diagnostics.record(
        level=level, event_name=event_name, message=message, values=values,
    )


def _tr(state: InteractiveState, *, key: str, **kwargs) -> str:
    """Translate using this terminal run's settings, never process globals."""
    return Localization(settings=state.frontend_services.settings).t(key=key, **kwargs)


def _print(state: InteractiveState, renderable) -> None:
    """Show command feedback dynamically when the owned shell is available"""
    if state.shell is not None:
        state.shell.show_notice(renderable=renderable)
    else:
        Console().print(renderable)


def _title(state: InteractiveState) -> None:
    """Update title with the run-local locale and diagnostic sink."""
    set_session_terminal_title(
        session=state.session,
        localization=Localization(settings=state.frontend_services.settings),
        diagnostics=state.agent_run.runtime.diagnostics,
    )


async def handle_slash_result(act: SlashResult, state: InteractiveState) -> bool:
    """Dispatch one slash result to the requested state transition"""

    if act.switch_session or act.do_new or act.do_branch or act.do_compress or act.do_reflect:
        reset_plan_panel(shell=state.shell, projection=state.projection)

    if act.switch_session:
        await _handle_switch_session(act=act, state=state)

        return True

    if act.do_compress:
        await _handle_compress(state=state)

        return True

    if act.poke_question is not None:
        _handle_poke(state=state, question=act.poke_question)

        return True

    if act.do_new:
        await _handle_new_chat(state=state, delete_current=act.delete_current)

        return True

    if act.do_branch:
        await _handle_branch(state=state)

        return True

    if act.do_reflect:
        await _handle_reflect(state=state)

        return True

    if act.mentor_action is not None:
        if act.mentor_action == "clear":
            state.mentor_task = ""
            state.mentor_pending_messages.clear()
            state.mentor_files = ""
            state.mentor_final = ""
            if state.mentor_session is not None:
                state.mentor_session.reset()
            if state.mentor_view is not None:
                state.mentor_view = None
            shell = state.shell

            if shell is not None:
                shell.set_mentor(text="")
        elif act.mentor_action == "disable":
            _clear_mentor(state=state)
        elif act.mentor_action == "instructions":
            state.frontend_services.settings.set_value(key="mentor_instructions", value=act.mentor_text.strip())
        elif act.mentor_action == "toggle":
            settings = state.frontend_services.settings
            settings.set_value(key="mentor_enabled", value=not settings.get(key="mentor_enabled", default=False))
        return True

    if act.mentor is not None:
        state.mentor = act.mentor
        state.mentor_task = ""
        state.mentor_pending_messages.clear()
        state.mentor_files = ""
        state.mentor_final = ""

        if state.mentor_session is not None:
            state.mentor_session.reset()

        if state.mentor_control_factory is None:
            raise RuntimeError("Mentor cancellation factory is not composed")
        state.mentor_view = MentorView(
            text=act.mentor.model_label,
            model_label=act.mentor.model_label,
            shell=state.shell, control_factory=state.mentor_control_factory,
        )
        shell = state.shell

        if shell is not None:
            shell.set_mentor(
                text=act.mentor.model_label,
                open_fn=state.mentor_view.open,
                status=state.mentor_view.status,
            )

        state.frontend_services.settings.set_value(key="mentor_enabled", value=True)

        return True

    if act.switch_api is not None:
        await _handle_switch_api(act=act, state=state)

    return True


class PokeRetrySink:
    """Display retry failures in the active mascot response"""

    def __init__(self, *, shell: Shell, question: str, phrase: str) -> None:
        """Bind retry events to one mascot request"""
        self.shell = shell
        self.question = question
        self.phrase = phrase

    def emit(self, event) -> None:
        """Show a scheduled retry without waiting for the next animation frame"""
        if isinstance(event, ModelRetryScheduled) and self.shell._mascot_question == self.question:
            error_name = str(event.error)

            if isinstance(event.error, Exception):
                error_name = type(event.error).__name__

            self.shell._mascot_retry = f" ({event.attempt}/{event.total} {error_name})"
            self.shell._mascot_answer = f"{self.phrase}{self.shell._mascot_retry}..."
            self.shell.invalidate()


async def _run_poke(state: InteractiveState, shell: Shell, question: str, context_block: str) -> None:
    """Fetch and reveal one mascot response independently from command dispatch"""
    phrase = shell.mascot_talk.pick(event="poke_thinking", force=True)
    assert phrase is not None
    thinking_task = asyncio.create_task(
        coro=shell.mascot_think(question=question, phrase=phrase.rstrip(".…")),
        name="mascot-poke-thinking",
    )

    try:
        try:
            _emotion, answer = await state.poke_answer(
                question=question,
                context_block=context_block,
                event_sink=PokeRetrySink(shell=shell, question=question, phrase=phrase.rstrip(".…")),
            )
        finally:
            thinking_task.cancel()

            with suppress(asyncio.CancelledError):
                await thinking_task

        if shell._mascot_question != question:
            return

        state.poke_history.append((question, answer))
        await shell.mascot_reveal(question=question, text=answer)
    except Exception as exc:
        if shell._mascot_question != question:
            return

        _diagnose(state=state, level="error", event_name="terminal.poke_failed", message="Mascot request failed", error=exc)
        shell._mascot_answer = _tr(state, key="poke.failed", error=str(exc)[:120])
        shell._mascot_complete = True
        shell.invalidate()


def _handle_poke(state: InteractiveState, question: str) -> None:
    """Start one isolated mascot request without holding the command queue"""
    shell = state.shell

    if shell is None or shell.mascot_talk is None or state.poke_answer is None:
        _print(state, renderable=f"  [{t(role='warning')}]Mascot helper is not available[/{t(role='warning')}]")

        return

    if not question:
        shell._set_mascot_hint(text=_tr(state, key="poke.empty_question"))

        return

    recent: list[str] = []
    user_message_indexes = [
        index for index, message in enumerate(state.session.messages) if message.role == "user"
    ][-5:]

    for position, message_index in enumerate(user_message_indexes):
        user_text = " ".join(state.session.messages[message_index].content.split())

        if len(user_text) > 200:
            user_text = f"{user_text[:200].rsplit(' ', 1)[0]}…"

        if position + 1 < len(user_message_indexes):
            round_end = user_message_indexes[position + 1]
        else:
            round_end = len(state.session.messages)

        assistant_text = ""

        for message in state.session.messages[message_index + 1 : round_end]:
            if message.role == "assistant":
                assistant_text = " ".join(message.content.split())

        if len(assistant_text) > 500:
            assistant_text = f"{assistant_text[:500].rsplit(' ', 1)[0]}…"

        recent_exchange = f"- User: {user_text}"

        if assistant_text:
            recent_exchange = f"{recent_exchange}\n  Main agent: {assistant_text}"

        recent.append(recent_exchange)

    context_sections: list[str] = []

    if state.poke_history:
        previous = [
            f"- User: {past_question}\n  You: {past_answer}"
            for past_question, past_answer in state.poke_history
        ]
        previous_text = "\n".join(previous)
        context_sections.append(f"Your previous replies to the user:\n{previous_text}")

    if recent:
        recent_text = "\n".join(recent)
        context_sections.append(f"Recent exchanges from the main conversation:\n{recent_text}")

    shell.start_mascot_request(
        question=question,
        request=_run_poke(
            state=state,
            shell=shell,
            question=question,
            context_block="\n\n".join(context_sections),
        ),
    )


async def _detach_previous_session_background(state: InteractiveState) -> None:
    """Prevent old-session subagent and shell completions reaching another chat."""
    agent_run = state.agent_run

    if agent_run is None:
        return

    state.background_resume_blocked = True
    await stop_background_subagent_tasks(ctx=agent_run.context)
    agent_run.runtime.background.discard_delivery()
    finish_working_round(ctx=agent_run.context, force=True, outcome="stopped")


async def _handle_switch_session(act: SlashResult, state: InteractiveState, *, history: Literal["ask", "tail"] = "ask") -> None:
    """Save the current session and activate the requested persisted session"""
    session_id = act.switch_session

    if session_id is None:
        return

    shell = state.shell
    start_index = 0

    if history == "tail":
        start_index = "tail"
    elif shell is not None:
        start_index = await choose_history_start(sessions=state.frontend_sessions, session_id=session_id, shell=shell)

    _diagnose(state=state, level="info", event_name="terminal.switch_session_start", message="Switching terminal session", session_id=session_id[:16])
    state.save_session()
    agent_run = state.agent_run
    if agent_run is not None:
        await _detach_previous_session_background(state=state)

    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0

    if agent_run is None:
        raise RuntimeError("Cannot switch sessions without an owned agent run")
    new_session = await state.frontend_sessions.switch_session(agent_run=agent_run, session_id=session_id)

    state._last_compress_round = new_session.compression_round_count
    state._auto_compress_last_msg = -1
    state.session = new_session

    state.pending_context = None
    state.msg_num = new_session.message_count
    state.mentor = None
    state.mentor_view = None
    state.mentor_task = ""
    state.mentor_pending_messages.clear()
    state.mentor_files = ""
    state.mentor_final = ""

    if state.mentor_session is not None:
        state.mentor_session.reset()

    if shell is not None:
        shell.set_mentor(text="")

    history_task = getattr(state, "_history_replay_task", None)
    if history_task is not None and not history_task.done():
        history_task.cancel()
        with suppress(asyncio.CancelledError):
            await history_task

    clear_terminal()

    if shell is None and history == "ask":
        # Headless callers have no event loop-driven terminal to refresh.
        print_session_history(session=new_session, store=state.projection.render_store, projection=state.projection)
    else:
        await print_session_history_async(
            session=new_session, store=state.projection.render_store,
            projection=state.projection, start_index=start_index,
        )

    restore_session_plan(state=state)
    _diagnose(state=state, level="info", event_name="terminal.switch_session_complete", message="Terminal session switched", session_id=session_id[:16])


async def _apply_compression(*, state: InteractiveState, compressed_text: str, model: str, preserve_pending: bool = False) -> str | None:
    """Save a summary and refresh the active conversation and terminal projection"""
    pending_messages = ()

    if preserve_pending:
        messages = state.agent_run.conversation.session.messages

        if messages and getattr(messages[-1], "tool_calls", None):
            pending_messages = (messages[-1],)

    compression_options = {}

    if pending_messages:
        compression_options["pending_messages"] = pending_messages

    try:
        await state.frontend_sessions.compress(
            agent_run=state.agent_run,
            session=state.session,
            compressed_text=compressed_text,
            model=model,
            **compression_options,
        )
    except Exception as exc:
        _diagnose(state=state, level="warning", event_name="terminal.compress_persist_failed", message="Compression was not saved; history retained", error=exc)
        _print(state, renderable=f"  [{t(role='error')}]{escape(str(exc))}[/{t(role='error')}]")
        return None

    compressed = state.session.latest_compression.summary
    state.pending_context = None
    state.msg_num = state.session.message_count
    state._last_compress_round = state.session.compression_round_count
    state._round_compress_rounds = state.session.compression_round_count
    state.compressed_at = await print_compressed_marker(summary=compressed)

    return compressed


async def _handle_compress(state: InteractiveState) -> str | None:
    """Generate and apply a full compression summary for the manual command"""
    _diagnose(state=state, level="info", event_name="terminal.compress_start", message="Manual compression started", session_id=state.session.id[:16], messages=state.session.message_count)

    if state.session.latest_compression is not None and not state.session.active_messages:
        _print(state, renderable=f"  {_tr(state, key='slash.nothing_to_compress')}")
        return

    history_text = CompressionService(session=state.session).build_compress_text()

    if not history_text.strip():
        return

    if state.agent_run is None:
        raise RuntimeError("Cannot compress history without an owned agent run")

    for attempt in range(1, 4):
        try:
            with _busy(state=state, label=f"{_tr(state, key='sh.compressing')} ({attempt}/3)"):
                result = await state.interrupt_controller.run_compression(
                    coroutine=state.frontend_maintenance.generate_compression(
                        history_text=history_text, action="compress",
                    ),
                    shell=state.shell,
                )

                if result is None:
                    return None

                compressed, compression_model = result
                compressed = compressed.strip()

                if not compressed:
                    raise RuntimeError(_tr(state, key="sh.compress_empty"))

            break
        except Exception as exc:
            _diagnose(state=state, level="warning", event_name="terminal.compress_failed", message="Manual compression attempt failed", error=exc, attempt=attempt)
            _print(state, renderable=f"  [{t(role='error')}]({attempt}/3) {escape(str(exc))}[/{t(role='error')}]")

            if attempt == 3:
                return None

    compressed = await _apply_compression(state=state, compressed_text=compressed, model=compression_model)

    if compressed is not None:
        _diagnose(state=state, level="info", event_name="terminal.compress_complete", message="Manual compression completed", session_id=state.session.id[:16])

    return compressed


async def _handle_new_chat(state: InteractiveState, *, delete_current: bool = False) -> None:
    """Replace the current conversation with a new empty session"""
    _diagnose(state=state, level="info", event_name="terminal.new_chat_start", message="New chat started")
    agent_run = state.agent_run

    if agent_run is not None:
        await _detach_previous_session_background(state=state)

    if delete_current:
        state.frontend_sessions.delete(session_id=state.session.id)
        pinned = state.frontend_services.pinned

        if pinned is not None and state.session.id in pinned.get_pinned():
            pinned.toggle(sid=state.session.id)
    else:
        state.save_session()

    state.projection.render_store.clear()

    if agent_run is None:
        raise RuntimeError("Cannot reset chat without an owned agent run")
    if agent_run.context.skills is not None:
        agent_run.context.skills.reset()

    if state.permissions is None:
        raise RuntimeError("Permission settings are not composed for this terminal run")
    state.permissions.reset_session()

    state.session = await state.frontend_sessions.new_chat(agent_run=agent_run, working_dir=state.workdir)

    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0
    state._last_compress_round = 0
    state._auto_compress_last_msg = -1

    state.msg_num = 0
    state.pending_context = None
    state.mentor = None
    state.mentor_view = None
    state.mentor_task = ""
    state.mentor_pending_messages.clear()
    state.mentor_files = ""
    state.mentor_final = ""

    if state.mentor_session is not None:
        state.mentor_session.reset()

    shell = state.shell

    if shell is not None:
        shell.set_mentor(text="")

    state.prompt_input.clear_images()
    _title(state)

    if shell is None:
        clear_terminal()
    else:
        shell.clear_terminal()

    meta = state.welcome_meta or {}
    panel = _build_welcome_panel(
        model=state.cur_model,
        session=state.session,
        workdir=state.workdir,
        n_lsp=meta.get("n_lsp", 0),
        n_mcp=meta.get("n_mcp", 0),
        tg_info=meta.get("tg_info", ""),
        localize=Localization(settings=state.frontend_services.settings).t,
        colors=lambda *, role: t(role=role, settings=state.frontend_services.settings),
        active_api=state.frontend_services.settings.get(key="active_api", default=""),
    )

    if shell is None:
        _print(state, renderable=panel)
    else:
        shell.print_block(renderable=panel)
        shell.ensure_static_blank()

    _diagnose(state=state, level="info", event_name="terminal.new_chat_complete", message="New chat ready")


async def _handle_branch(state: InteractiveState) -> None:
    """Create an independent session from the current persisted conversation"""
    old_session = state.session
    await _detach_previous_session_background(state=state)
    state.save_session()
    _diagnose(state=state, level="info", event_name="terminal.branch_start", message="Branching session", session_id=old_session.id[:16], messages=len(old_session.messages))
    state.projection.render_store.clear()
    agent_run = state.agent_run

    if agent_run is None:
        raise RuntimeError("Cannot branch without an owned agent run")
    new_session = await state.frontend_sessions.branch(agent_run=agent_run, session=old_session)

    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0
    state._last_compress_round = new_session.compression_round_count
    state._auto_compress_last_msg = -1
    state.session = new_session

    state.msg_num = new_session.message_count
    state.pending_context = None
    state.mentor = None
    state.mentor_view = None
    state.mentor_task = ""
    state.mentor_pending_messages.clear()
    state.mentor_files = ""
    state.mentor_final = ""

    if state.mentor_session is not None:
        state.mentor_session.reset()

    shell = state.shell

    if shell is not None:
        shell.set_mentor(text="")

    _title(state)

    _diagnose(state=state, level="info", event_name="terminal.branch_complete", message="Session branched", session_id=new_session.id[:16])


async def _handle_reflect(state: InteractiveState) -> None:
    """Run a reflection turn through the current agent execution path"""
    state.msg_num += 1
    reflect_event = format_runtime_event("reflect_task", REFLECT_PROMPT)
    state.session.add_runtime_event(content=reflect_event, model=state.cur_model)

    if state.shell is not None:
        state.shell.print_static(renderable=Text(REFLECT_PROMPT))
    else:
        Console().print(Text(REFLECT_PROMPT))

    presenter = create_run_presenter(state=state)
    agent_run = state.agent_run
    agent_context = agent_run.context
    helper_run = None
    previous_interactions = None

    try:
        routes = state.model_routes
        if routes is None:
            raise RuntimeError("Model routes are not composed for /reflect")
        if routes.action_uses_helper(action="reflect"):
            route = routes.effective_action_route(
                action="reflect",
                main_provider=agent_run.model.provider_id,
                main_model=agent_run.model.model_id,
            )
            if state.make_api_session is None:
                raise RuntimeError("Model session factory is not composed for /reflect")
            helper_session = state.make_api_session(
                provider_id=route.provider_id, model_id=route.model_id,
            )
            helper_run = state.frontend_services.create_agent_run(
                provider_id=route.provider_id,
                model_id=route.model_id,
                display_name=route.model_id,
                working_directory=state.workdir,
                mode=state.mode_state["mode"],
                session=state.session,
                api_session=helper_session,
                delivery=LiveDelivery(),
                continuation=recorded_continuation,
                working_round=start_working_round,
                background=True,
                event_sink=presenter,
                permission_policy=state.permission_policy,
                interaction_port=state.interaction_port,
                subagent_max_concurrency=state.frontend_services.settings.get(key="subagent.max_concurrency", default=30),
            )

            with helper_run.conversation.activate():
                restore_api_session_history(session=state.session, api_session=helper_session)

            agent_context = helper_run.context
            coroutine = helper_run.execute(
                request=AgentRunRequest(
                    request=UserRequest(text=reflect_event),
                    is_continuation=state.msg_num > 1,
                    event_sink=presenter,
                )
            )
        else:
            if state.telegram_interactions is not None:
                previous_interactions = agent_run.interaction_port, agent_context.permission_policy
                agent_run.interaction_port = state.interaction_port
                agent_context.permission_policy = state.permission_policy

            coroutine = agent_run.execute(
                request=AgentRunRequest(
                    request=UserRequest(text=reflect_event),
                    is_continuation=state.msg_num > 1,
                    event_sink=presenter,
                )
            )

        with use_cli_projection(projection=state.projection):
            state.last_elapsed, _ = await _run_with_interrupt(
                coroutine=coroutine,
                session=state.session,
                agent_context=agent_context,
                session_service=state.frontend_services.sessions,
                shell=state.shell,
                controller=state.interrupt_controller,
                diagnostics=state.agent_run.runtime.diagnostics,
                colors=lambda *, role: t(role=role, settings=state.frontend_services.settings),
            )
    except Exception as exc:
        _diagnose(state=state, level="error", event_name="terminal.reflect_failed", message="Reflection failed", error=exc)
        _print(state, renderable=f"  [{t(role='error')}]{escape(str(exc))}[/{t(role='error')}]")
    finally:
        if previous_interactions is not None:
            agent_run.interaction_port, agent_context.permission_policy = previous_interactions

        if helper_run is not None:
            await helper_run.close()

            with agent_run.conversation.activate():
                restore_api_session_history(session=state.session, api_session=agent_run.conversation.session)

    _print_response_separator(shell=state.shell)


async def _handle_switch_api(act: SlashResult, state: InteractiveState) -> None:
    """Replace the active provider conversation and restore current history"""
    provider_id = act.switch_api

    if not provider_id:
        return

    model_id = act.switch_api_model or ""
    _diagnose(state=state, level="info", event_name="terminal.switch_api_start", message="Switching model", provider=provider_id, model=model_id)
    agent_run = state.agent_run

    if agent_run is not None:
        runtime = state.frontend_runtime

        if runtime is None:
            raise RuntimeError("Frontend runtime is not composed")

        provider = state.frontend_services.providers.get_provider(provider_id=provider_id)
        display_name = model_id

        if provider is not None:
            selected = next((model for model in provider.models if model.model_id == model_id), None)

            if selected is not None:
                display_name = selected.display_name

        await runtime.activate_model(provider_id=provider_id, model_id=model_id, display_name=display_name)
    if model_id:
        provider = state.frontend_services.providers.get_provider(provider_id=provider_id)
        model_info = None

        if provider is not None:
            model_info = next(
                (model for model in provider.models if model.model_id == model_id),
                None,
            )

        if model_info is not None:
            state.cur_model = model_info.display_name
        else:
            state.cur_model = model_id

    state._last_compress_round = getattr(
        state, "_last_compress_round", state.session.compression_round_count
    )
    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state.pending_context = None
    state.msg_num = state.session.message_count
    _diagnose(state=state, level="info", event_name="terminal.switch_api_complete", message="Model switched", provider=provider_id, model=model_id)
