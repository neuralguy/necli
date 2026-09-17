"""Dispatch slash-command results and apply their interactive state transitions

Objects:
    _poke_history - Stores recent mascot question and answer pairs for isolated follow-up context
    _background_commit_tasks - Tracks commit-agent tasks so interactive shutdown can cancel owned work

Functions:
    _busy - Exposes a temporary busy indicator through the shell or Rich fallback
    handle_slash_result - Dispatches one slash result to the state transition it requests
    _run_poke - Fetches and reveals one mascot response independently from command dispatch
    _handle_poke - Starts one isolated mascot request without holding the command queue
    _handle_tg_toggle - Starts or stops the Telegram bridge for the current interactive state
    _handle_switch_session - Saves the current session and activates a persisted session
    _handle_compress - Records a compression summary without deleting persisted history
    stop_background_commit_tasks - Cancels and joins commit-agent tasks owned by the interactive process
    _handle_commit - Starts one background commit agent and registers its completion handling
    _handle_new_chat - Replaces the current conversation with a new empty session
    _handle_branch - Creates an independent session from the current persisted conversation
    _handle_reflect - Runs a reflection turn through the current agent execution path
    _handle_switch_api - Replaces the active provider conversation and restores current history
"""

import asyncio
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress

from rich.console import Console
from rich.markup import escape
from rich.spinner import Spinner

import agent as gsagent
import config
from agent.bootstrap import create_agent_run
from agent.commit_agent import run_commit_agent
from agent.loop import stop_background_subagent_tasks
from agent.models import UserRequest
from apis.agent_adapter import (
    ApiSession,
    api_compress_history,
    api_new_chat,
    api_poke,
    create_api_session,
    restore_api_session_history,
)
from apis.helper_models import action_uses_helper, effective_action_route
from apis.registry import get_definition
from commands.helpers import _print_response_separator, _run_with_interrupt
from commands.interactive_state import InteractiveState
from commands.slash import SlashResult
from config.i18n import t as tr
from config.logger import logger
from config.permissions import reset_session as reset_permissions_session
from config.themes import t
from memory.memdir import scan_memories
from prompts.session import COMPRESS_PROMPT, REFLECT_PROMPT
from session import storage
from session.session import Session
from skills import reset_active_skills
from telegram.bridge import get_bridge
from telegram.commands import cmd_start, register_tg_menu
from ui.agent.goal_view import GoalView
from ui.agent.plan_view import reset_plan_panel
from ui.agent.presenter import RichAgentPresenter
from ui.agent.replay import (
    clear_terminal,
    print_compressed_marker,
    print_history_cleared_marker,
    print_session_history,
)
from ui.shell import Shell, ensure_static_blank, get_shell, print_static
from ui.task_indicator import TaskIndicator
from ui.terminal_title import set_session_terminal_title

_poke_history: deque[tuple[str, str]] = deque(maxlen=5)
_background_commit_tasks: set[asyncio.Task] = set()


@contextmanager
def _busy(label: str) -> Iterator[None]:
    """Expose a busy indicator through the active shell or Rich fallback"""
    shell = get_shell()

    if shell is None:
        with Console().status(
            status=f"[bold {t(role='info')}]{label}[/bold {t(role='info')}]",
            spinner="dots",
        ):
            yield

        return

    spinner = Spinner(
        name="dots",
        text=label,
        style=f"bold {t(role='info')}",
    )

    def busy_provider() -> Spinner:
        """Return the live spinner so shell refreshes animate the busy zone"""
        return spinner

    shell.set_dynamic(key="busy", renderable=busy_provider)

    try:
        yield
    finally:
        shell.clear_dynamic(key="busy")


async def handle_slash_result(act: SlashResult, state: InteractiveState) -> bool:
    """Dispatch one slash result to the requested state transition"""

    if act.switch_session or act.do_new or act.do_branch or act.do_compress or act.do_reflect:
        reset_plan_panel()

    if act.switch_session:
        await _handle_switch_session(act=act, state=state)

        return True

    if act.do_compress:
        await _handle_compress(state=state)

        return True

    if act.do_commit:
        _handle_commit(act=act, state=state)

        return True

    if act.poke_question is not None:
        _handle_poke(state=state, question=act.poke_question)

        return True

    if act.do_new:
        await _handle_new_chat(state=state)

        return True

    if act.do_branch:
        await _handle_branch(state=state)

        return True

    if act.do_reflect:
        await _handle_reflect(state=state)

        return True

    if act.goal is not None:
        state.goal = act.goal
        state.goal_view = GoalView(
            text=act.goal.text,
            model_label=act.goal.model_label,
        )
        shell = get_shell()

        if shell is not None:
            shell.set_goal(
                text=act.goal.text,
                open_fn=state.goal_view.open,
                status=state.goal_view.status,
            )

        return True

    if act.switch_api is not None:
        await _handle_switch_api(act=act, state=state)

    if act.tg_toggle is not None:
        await _handle_tg_toggle(enable=act.tg_toggle, state=state)

    return True


async def _run_poke(shell: Shell, question: str, context_block: str) -> None:
    """Fetch and reveal one mascot response independently from command dispatch"""
    phrase = shell.mascot_talk.pick(event="poke_thinking", force=True)
    assert phrase is not None
    thinking_task = asyncio.create_task(
        coro=shell.mascot_think(question=question, phrase=phrase.rstrip(".…")),
        name="mascot-poke-thinking",
    )

    try:
        try:
            _emotion, answer = await api_poke(
                question=question,
                context_block=context_block,
            )
        finally:
            thinking_task.cancel()

            with suppress(asyncio.CancelledError):
                await thinking_task

        if shell._mascot_question != question:
            return

        _poke_history.append((question, answer))
        await shell.mascot_reveal(question=question, text=answer)
    except Exception as exc:
        if shell._mascot_question != question:
            return

        logger.exception(f"poke failed: {exc}")
        shell._mascot_answer = tr(key="poke.failed", error=str(exc)[:120])
        shell._mascot_complete = True
        shell.invalidate()


def _handle_poke(state: InteractiveState, question: str) -> None:
    """Start one isolated mascot request without holding the command queue"""
    shell = get_shell()

    if shell is None or shell.mascot_talk is None:
        print_static(
            renderable=f"  [{tr(key='warning')}]{tr(key='poke.unavailable')}[/{tr(key='warning')}]"
        )

        return

    if not question:
        shell._set_mascot_hint(text=tr(key="poke.empty_question"))

        return

    user_memories = [
        memory
        for memory in scan_memories(working_dir=state.workdir, scope="global")
        if memory.type == "user"
    ]
    user_memories.sort(key=lambda memory: memory.updated or "", reverse=True)
    facts: list[str] = []

    for memory in user_memories[:3]:
        body = " ".join(memory.body.split())

        if len(body) > 200:
            body = body[:200].rsplit(" ", 1)[0]

        if body:
            facts.append(f"- {body}")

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

    if facts:
        context_sections.append("\n".join(facts))

    if _poke_history:
        previous = [
            f"- User: {past_question}\n  You: {past_answer}"
            for past_question, past_answer in _poke_history
        ]
        previous_text = "\n".join(previous)
        context_sections.append(f"Your previous replies to the user:\n{previous_text}")

    if recent:
        recent_text = "\n".join(recent)
        context_sections.append(f"Recent exchanges from the main conversation:\n{recent_text}")

    shell.start_mascot_request(
        question=question,
        request=_run_poke(
            shell=shell,
            question=question,
            context_block="\n\n".join(context_sections),
        ),
    )


async def _handle_tg_toggle(enable: bool, state: InteractiveState) -> None:
    """Start or stop the Telegram bridge for the current interactive state"""
    bridge = get_bridge()

    if enable:
        if bridge.is_running:
            return

        token = config.get_telegram_bot_token()
        chat_id = config.get_telegram_chat_id()

        if not token or not chat_id:
            return

        try:
            started = await bridge.start(token=token, chat_id=int(chat_id))
        except Exception as exc:
            logger.warning(f"Telegram bridge start failed: {exc}")

            return

        if started[0]:
            register_tg_menu(state=state)
            await cmd_start(arg="", message=None)

        return

    if not bridge.is_running:
        return

    try:
        bridge.send(text="🔴 <b>Bridge disabled</b>")
        await bridge.stop()
    except Exception as exc:
        logger.warning(f"Telegram bridge stop failed: {exc}")


async def _handle_switch_session(act: SlashResult, state: InteractiveState) -> None:
    """Save the current session and activate the requested persisted session"""
    session_id = act.switch_session

    if session_id is None:
        return

    logger.info(f"switch_session start: {session_id[:16]}")
    new_session = storage.load(session_id=session_id)

    if new_session is None:
        logger.warning(f"switch_session not found: {session_id}")

        return

    state.save_session()
    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0
    state._last_compress_round = new_session.compression_round_count
    state._auto_compress_last_msg = -1
    state.session = new_session
    agent_run = state.agent_run

    if agent_run is not None:
        agent_run.replace_session(session=new_session)
        agent_run.conversation.reset()

        with agent_run.conversation.activate():
            restore_api_session_history(session=new_session)
    else:
        restore_api_session_history(session=new_session)

    state.pending_context = None
    state.msg_num = new_session.message_count
    state.goal = None
    state.goal_view = None
    shell = get_shell()

    if shell is not None:
        shell.set_goal(text="")

    clear_terminal()

    if agent_run is not None:
        print_session_history(
            session=new_session,
            store=agent_run.context.render_store,
        )
    else:
        print_session_history(session=new_session)

    logger.info(f"switch_session complete: {session_id[:16]}")


async def _handle_compress(state: InteractiveState) -> None:
    """Record a full compression summary without deleting persisted history"""
    logger.info(
        f"compress start: session={state.session.id[:16]} messages={state.session.message_count}"
    )

    if state.session.latest_compression is not None and not state.session.active_messages:
        print_static(renderable=f"  {tr(key='slash.nothing_to_compress')}")
        return

    history_text = state.session.build_compress_text()

    if not history_text.strip():
        return

    if state.agent_run is not None:
        conversation_context = state.agent_run.conversation.activate()
    else:
        conversation_context = nullcontext()

    with conversation_context:
        try:
            with _busy(label=tr(key="sh.compressing")):
                compressed, compression_model = await api_compress_history(
                    compress_prompt=f"{COMPRESS_PROMPT}\n\n{history_text}",
                    action="compress",
                )
        except Exception as exc:
            logger.warning(f"compress failed: {exc}")
            print_static(renderable=f"  [{t(role='error')}]{escape(str(exc))}[/{t(role='error')}]")

            return

        compressed = compressed.strip()

        if not compressed:
            return

        state.session.compress_reset(
            compressed_text=compressed,
            model=compression_model,
        )
        storage.save(session=state.session)
        await api_new_chat()
        restore_api_session_history(session=state.session)

    state.pending_context = None
    state.msg_num = state.session.message_count
    state._last_compress_round = state.session.compression_round_count
    state._round_compress_rounds = state.session.compression_round_count
    state.compressed_at = print_compressed_marker(summary=compressed)
    logger.info(f"compress complete: session={state.session.id[:16]}")


async def stop_background_commit_tasks() -> None:
    """Cancel and join commit-agent tasks owned by the interactive process"""
    tasks = list(_background_commit_tasks)
    _background_commit_tasks.clear()

    for task in tasks:
        task.cancel()

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _handle_commit(act: SlashResult, state: InteractiveState) -> None:
    """Start one background commit agent and register its completion handling"""
    main_provider = config.get_active_api()

    if not main_provider:
        return

    route = effective_action_route(
        action="commit",
        main_provider=main_provider,
        main_model=config.get_active_api_model() or "",
    )
    provider_id = route.provider_id
    model_id = route.model_id
    logger.info(
        f"commit-agent start: provider={provider_id} model={model_id} workdir={state.workdir}"
    )
    indicator = TaskIndicator(key="commit", title="/commit")

    async def runner() -> str:
        """Run the commit agent while forwarding status to its task indicator"""
        return await run_commit_agent(
            provider_id=provider_id,
            model_id=model_id,
            working_dir=state.workdir,
            hint=act.commit_hint,
            on_status=indicator.update,
        )

    def done(task: asyncio.Task) -> None:
        """Finalize one commit-agent task and surface failures in static output"""
        _background_commit_tasks.discard(task)
        indicator.finish()

        try:
            text = task.result().strip()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning(f"commit-agent failed: {exc}")
            ensure_static_blank()
            print_static(
                renderable=f"[{t(role='error')}]✗ commit: {escape(str(exc))}[/{t(role='error')}]"
            )
            ensure_static_blank()

            return

        logger.info(f"commit-agent complete: {text.replace(chr(10), ' ')[:200]}")

    task = asyncio.ensure_future(runner())
    _background_commit_tasks.add(task)
    task.add_done_callback(done)
    indicator.start()


async def _handle_new_chat(state: InteractiveState) -> None:
    """Replace the current conversation with a new empty session"""
    logger.info("new_chat start")
    agent_run = state.agent_run

    if agent_run is not None:
        await stop_background_subagent_tasks(ctx=agent_run.context)

    state.save_session()
    await api_new_chat()
    reset_active_skills()
    reset_permissions_session()
    state.session = Session(working_dir=state.workdir)
    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0
    state._last_compress_round = 0
    state._auto_compress_last_msg = -1

    if agent_run is not None:
        agent_run.replace_session(session=state.session)
        agent_run.conversation.reset()

    state.msg_num = 0
    state.pending_context = None
    state.goal = None
    state.goal_view = None
    shell = get_shell()

    if shell is not None:
        shell.set_goal(text="")

    state.prompt_input.clear_images()
    set_session_terminal_title(session=state.session)
    state.history_cleared_at = print_history_cleared_marker()
    logger.info("new_chat complete")


async def _handle_branch(state: InteractiveState) -> None:
    """Create an independent session from the current persisted conversation"""
    old_session = state.session
    state.save_session()
    logger.info(f"branch start: session={old_session.id[:16]} messages={len(old_session.messages)}")
    new_session = Session(working_dir=old_session.working_dir)
    new_session.copy_history_from(source=old_session)

    if old_session.messages:
        first_user = next(
            (message.content for message in old_session.messages if message.role == "user"),
            "",
        )

        if first_user:
            new_session._rename_for_first_message(user_text=first_user)

    storage.save(session=new_session)
    task = getattr(state, "_round_compress_task", None)

    if task is not None and not task.done():
        task.cancel()

    state._round_compress_task = None
    state._round_compress_pending = None
    state._round_compress_rounds = 0
    state._last_compress_round = new_session.compression_round_count
    state._auto_compress_last_msg = -1
    state.session = new_session
    agent_run = state.agent_run

    if agent_run is not None:
        agent_run.replace_session(session=new_session)
        agent_run.conversation.reset()

    state.msg_num = new_session.message_count
    state.pending_context = None
    state.goal = None
    state.goal_view = None
    shell = get_shell()

    if shell is not None:
        shell.set_goal(text="")

    set_session_terminal_title(session=new_session)

    if agent_run is not None:
        with agent_run.conversation.activate():
            await api_new_chat()
            restore_api_session_history(session=new_session)
    else:
        await api_new_chat()
        restore_api_session_history(session=new_session)

    logger.info(f"branch complete: session={new_session.id[:16]}")


async def _handle_reflect(state: InteractiveState) -> None:
    """Run a reflection turn through the current agent execution path"""
    state.msg_num += 1
    state.session.add_system_message(content="[/reflect]", model=state.cur_model)
    presenter = RichAgentPresenter()
    agent_run = state.agent_run
    agent_context = None

    if agent_run is not None:
        agent_context = agent_run.context

    helper_run = None

    try:
        if agent_run is not None and action_uses_helper(action="reflect"):
            route = effective_action_route(
                action="reflect",
                main_provider=agent_run.model.provider_id,
                main_model=agent_run.model.model_id,
            )
            helper_session = ApiSession(
                provider_id=route.provider_id,
                model_id=route.model_id,
            )
            helper_run = create_agent_run(
                provider_id=route.provider_id,
                model_id=route.model_id,
                display_name=route.model_id,
                working_directory=state.workdir,
                mode=state.mode_state["mode"],
                session=state.session,
                api_session=helper_session,
                event_sink=presenter,
            )

            with helper_run.conversation.activate():
                restore_api_session_history(session=state.session)

            agent_context = helper_run.context
            coroutine = helper_run.execute_interactive(
                request=UserRequest(text=REFLECT_PROMPT),
                is_continuation=state.msg_num > 1,
                event_sink=presenter,
            )
        elif agent_run is not None:
            coroutine = agent_run.execute_interactive(
                request=UserRequest(text=REFLECT_PROMPT),
                is_continuation=state.msg_num > 1,
                event_sink=presenter,
            )
        else:
            coroutine = gsagent.run_agent_interactive(
                user_message=REFLECT_PROMPT,
                model=state.cur_model,
                working_dir=state.workdir,
                is_continuation=state.msg_num > 1,
                session=state.session,
                mode=state.mode_state["mode"],
                event_handler=presenter,
            )

        state.last_elapsed, _ = await _run_with_interrupt(
            coroutine=coroutine,
            session=state.session,
            agent_context=agent_context,
        )
    except Exception as exc:
        logger.exception("/reflect failed")
        print_static(renderable=f"  [{t(role='error')}]{escape(str(exc))}[/{t(role='error')}]")
    finally:
        if helper_run is not None:
            await helper_run.close()

            if agent_run is not None:
                with agent_run.conversation.activate():
                    restore_api_session_history(session=state.session)

    _print_response_separator()


async def _handle_switch_api(act: SlashResult, state: InteractiveState) -> None:
    """Replace the active provider conversation and restore current history"""
    provider_id = act.switch_api

    if not provider_id:
        return

    model_id = act.switch_api_model or ""
    logger.info(f"switch_api start: provider={provider_id} model={model_id}")
    agent_run = state.agent_run

    if agent_run is not None:
        api_session = agent_run.conversation.session
        api_session.provider_id = provider_id
        api_session.model_id = model_id
        api_session._llm = None
        api_session._llm_kwargs = {}
        agent_run.model = agent_run.conversation.selection
    else:
        api_session = create_api_session(
            provider_id=provider_id,
            model_id=model_id,
        )

    if model_id:
        definition = get_definition(provider_id=provider_id)
        model_info = None

        if definition is not None:
            model_info = definition.get_model_info(model_id=model_id)

        if model_info is not None:
            state.cur_model = model_info.display_name
        else:
            state.cur_model = model_id

    if agent_run is None:
        restore_api_session_history(session=state.session)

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
    logger.info(f"switch_api complete: provider={provider_id} model={model_id}")
