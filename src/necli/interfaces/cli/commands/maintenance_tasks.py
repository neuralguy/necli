import asyncio

from rich.markup import escape

from necli.application.autoprune_policy import AutoprunePolicy
from necli.core.models.constants import DEFAULT_CONTEXT_LIMIT
from necli.interfaces.cli.commands.activity_display import _diagnose, _log_task_error
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.ui.agent.shell_scope import ensure_static_blank
from necli.interfaces.cli.ui.agent.shell_scope import print_static as _static
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.configuration.themes import t


def _maybe_launch_recap(state: InteractiveState) -> None:
    """Schedule a detached recap generation on each configured message interval"""

    if state.msg_num <= 0 or state.msg_num % 10 != 0:
        return

    try:
        transcript = state.frontend_maintenance.recap_source(session=state.session)
    except Exception as exc:
        _diagnose(
            state=state,
            level="debug",
            event_name="terminal.recap_source_failed",
            message="Recap source failed",
            error=exc,
        )
        return

    if not transcript.strip():
        return

    async def _run_recap() -> str:
        """Generate one recap text for the captured transcript"""

        try:
            return await state.frontend_maintenance.generate_recap(conversation_text=transcript)
        except Exception as exc:
            _diagnose(
                state=state,
                level="debug",
                event_name="terminal.recap_generation_failed",
                message="Recap generation failed",
                error=exc,
            )
            return ""

    try:
        state.recap_task = asyncio.ensure_future(_run_recap())
        _diagnose(
            state=state,
            level="info",
            event_name="terminal.recap_launched",
            message="Recap generation launched",
            message_number=state.msg_num,
            session_id=state.session.id,
        )
    except Exception as exc:
        _diagnose(
            state=state,
            level="debug",
            event_name="terminal.recap_task_failed",
            message="Recap task creation failed",
            error=exc,
        )
        state.recap_task = None


def _schedule_recap_output(state: InteractiveState) -> None:
    """Detach recap delivery from the sequential turn worker"""

    generation_task = state.recap_task

    if generation_task is None:
        return

    state.recap_task = None

    async def _deliver() -> None:
        """Print the generated recap after the detached request completes"""

        try:
            text = await generation_task
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _diagnose(
                state=state,
                level="debug",
                event_name="terminal.recap_await_failed",
                message="Awaiting recap failed",
                error=exc,
            )
            return

        if not text or not text.strip():
            return

        ensure_static_blank()
        _static(renderable=f"[italic grey62]☷ {escape(text.strip())}[/italic grey62]")
        ensure_static_blank()

    try:
        output_task = asyncio.create_task(_deliver(), name="recap-output")
    except Exception as exc:
        _diagnose(
            state=state,
            level="debug",
            event_name="terminal.recap_output_failed",
            message="Recap output scheduling failed",
            error=exc,
        )
        generation_task.cancel()
        return

    state.recap_background_tasks.update((generation_task, output_task))
    generation_task.add_done_callback(state.recap_background_tasks.discard)
    output_task.add_done_callback(state.recap_background_tasks.discard)
    output_task.add_done_callback(lambda task: _log_task_error(task, state=state))


async def _stop_recap_tasks(state: InteractiveState) -> None:
    """Cancel recap generation and delivery tasks during shutdown"""

    tasks = set(state.recap_background_tasks)

    if state.recap_task is not None:
        tasks.add(state.recap_task)

    state.recap_task = None
    state.recap_background_tasks.clear()

    for task in tasks:
        task.cancel()

    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            continue
        except Exception as exc:
            _diagnose(
                state=state,
                level="error",
                event_name="terminal.recap_shutdown_failed",
                message="Recap task failed during shutdown",
                error=exc,
            )


async def _stop_round_compress_task(state: InteractiveState) -> None:
    """Cancel an active round-compression request during shutdown"""

    task = getattr(state, "_round_compress_task", None)
    state._round_compress_task = None
    state._round_compress_pending = None

    if task is None or task.done():
        return

    task.cancel()

    try:
        await task
    except asyncio.CancelledError:
        return
    except Exception as exc:
        _diagnose(
            state=state,
            level="error",
            event_name="terminal.compress_shutdown_failed",
            message="Compression task failed during shutdown",
            error=exc,
        )


def _autoprune_profile(*, state: InteractiveState) -> str | None:
    """Return the active compression profile from this run's settings."""
    try:
        services = state.frontend_services
        if services is None:
            return None
        policy = AutoprunePolicy(settings=services.settings)
        capabilities = state.agent_run.conversation.capabilities
        if policy.applies("autoprune_safety_compress", capabilities):
            return policy.feature_profile("autoprune_safety_compress")
        return None
    except Exception as exc:
        _diagnose(
            state=state,
            level="debug",
            event_name="terminal.prune_profile_failed",
            message="Compression profile resolution failed",
            error=exc,
        )
        return None


def _context_window(*, state: InteractiveState) -> int:
    """Read the selected provider model's context window, never a global model name."""
    services = state.frontend_services
    settings = services.settings
    provider_id = str(settings.get(key="active_api", default="") or "")
    model_id = str(settings.get(key="active_api_model", default="") or "")
    provider = services.providers.get_provider(provider_id=provider_id) if provider_id else None
    selected = (
        next((model for model in provider.models if model.model_id == model_id), None)
        if provider
        else None
    )
    return max(1, int(getattr(selected, "context_window", 0) or DEFAULT_CONTEXT_LIMIT))


async def _generate_round_compress(
    state: InteractiveState,
    *,
    session_id: str,
    rounds: int,
    tail_index: int,
    history_text: str,
) -> None:
    """Generate a round-compression summary outside the sequential turn queue"""

    try:
        compressed, compression_model = await state.frontend_maintenance.generate_compression(
            history_text=history_text
        )
        compressed = compressed.strip()

        if not compressed:
            _diagnose(
                state=state,
                level="warning",
                event_name="terminal.compress_empty",
                message="Generated compression summary empty",
            )

            if getattr(state, "_round_compress_rounds", 0) == rounds:
                state._round_compress_rounds = 0

            return

        state._round_compress_pending = {
            "session_id": session_id,
            "rounds": rounds,
            "tail_index": tail_index,
            "history_text": history_text,
            "compressed": compressed,
            "model": compression_model,
        }
        await asyncio.sleep(0)
        queue = getattr(state, "agent_queue", None)

        if queue is None or not queue.busy:
            await _apply_pending_round_compress(state=state)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if getattr(state, "_round_compress_rounds", 0) == rounds:
            state._round_compress_rounds = 0

        _diagnose(
            state=state,
            level="warning",
            event_name="terminal.compress_generation_failed",
            message="Round compression generation failed",
            error=exc,
        )
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='autoprune.round_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )
    finally:
        current = asyncio.current_task()

        if getattr(state, "_round_compress_task", None) is current:
            state._round_compress_task = None


async def _apply_pending_round_compress(state: InteractiveState) -> bool:
    """Apply a ready round-compression summary on a safe history boundary"""

    pending = getattr(state, "_round_compress_pending", None)

    if not pending:
        return False

    sess = state.session
    tail_index = int(pending["tail_index"])
    same_source = state.frontend_maintenance.source_is_current(
        session=sess,
        session_id=str(pending["session_id"]),
        tail_index=tail_index,
        history_text=str(pending["history_text"]),
    )

    if not same_source:
        state._round_compress_pending = None

        if getattr(state, "_round_compress_rounds", 0) == int(pending["rounds"]):
            state._round_compress_rounds = 0

        _diagnose(
            state=state,
            level="info",
            event_name="terminal.compress_stale",
            message="Compression summary dropped because history changed",
        )
        return False

    state._round_compress_pending = None

    try:
        rounds = int(pending["rounds"])
        await state.frontend_maintenance.commit_compression(
            agent_run=state.agent_run,
            session=sess,
            compressed_text=str(pending["compressed"]),
            tail_index=tail_index,
            model=str(pending["model"]),
        )
        state.pending_context = None
        state._last_compress_round = sess.compression_round_count
        state._round_compress_rounds = sess.compression_round_count
        _diagnose(
            state=state,
            level="info",
            event_name="terminal.compress_applied",
            message="Round compression applied",
            rounds=sess.compression_round_count,
            context_tokens=sess.context_tokens,
        )
        saved_chars = max(
            0,
            len(str(pending["history_text"])) - len(str(pending["compressed"])),
        )
        _static(
            renderable=f"[{t(role='success')}]✓[/{t(role='success')}] "
            f"{tr(key='autoprune.round_compress_done', rounds=rounds, saved=saved_chars)}"
        )
        _static(renderable="")

        try:
            if state.mascot_hooks is not None:
                state.mascot_hooks.notify_context(pruned=True)
        except Exception as exc:
            _diagnose(
                state=state,
                level="debug",
                event_name="terminal.compress_mascot_failed",
                message="Mascot context update failed",
                error=exc,
            )

        return True
    except Exception as exc:
        if getattr(state, "_round_compress_rounds", 0) == int(pending["rounds"]):
            state._round_compress_rounds = 0

        _diagnose(
            state=state,
            level="warning",
            event_name="terminal.compress_apply_failed",
            message="Compression could not be applied",
            error=exc,
        )
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='autoprune.round_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )
        return False


async def _maybe_auto_compress(state: InteractiveState) -> None:
    """Start LLM history compression when any configured threshold is reached"""

    try:
        profile = _autoprune_profile(state=state)

        if profile is None:
            return

        policy = AutoprunePolicy(settings=state.frontend_services.settings)
        if not policy.profile_get(profile=profile, key="autoprune_safety_compress", default=True):
            return

        sess = state.session
        rounds = sess.message_count
        ctx_tokens = sess.context_tokens
        every = int(
            policy.profile_get(profile=profile, key="autoprune_compress_every_rounds", default=10)
        )
        at_tokens = int(
            policy.profile_get(profile=profile, key="autoprune_compress_at_tokens", default=200_000)
        )
        safety_percent = int(
            policy.profile_get(profile=profile, key="autoprune_safety_percent", default=90)
        )
        ctx_limit = _context_window(state=state)
        base_round = getattr(state, "_last_compress_round", sess.compression_round_count)
        hit_rounds = (rounds - base_round) >= every
        hit_tokens = ctx_tokens >= at_tokens
        hit_percent = False

        if ctx_limit > 0:
            hit_percent = ctx_tokens / ctx_limit >= safety_percent / 100

        if not (hit_rounds or hit_tokens or hit_percent):
            return

        if rounds == getattr(state, "_round_compress_rounds", 0):
            return

        task = getattr(state, "_round_compress_task", None)

        if task is not None and not task.done():
            return

        if getattr(state, "_round_compress_pending", None) is not None:
            return

        _diagnose(
            state=state,
            level="info",
            event_name="terminal.auto_compress_trigger",
            message="Automatic compression triggered",
            session_id=sess.id,
            rounds=rounds,
            context_tokens=ctx_tokens,
            hit_rounds=hit_rounds,
            hit_tokens=hit_tokens,
            hit_percent=hit_percent,
        )
        _static(renderable=f"[dim]⚙︎ {tr(key='autoprune.round_compress_start', n=rounds)}[/dim]")

        tail_index = sess.tail_split_index(keep_recent_rounds=4)

        if tail_index <= 0:
            tail_index = len(sess.messages)

        if tail_index <= 0:
            return

        history_text = state.frontend_maintenance.compression_source(
            session=sess, tail_index=tail_index
        )

        if not history_text.strip():
            return

        state._round_compress_rounds = rounds
        state._round_compress_task = asyncio.create_task(
            _generate_round_compress(
                state=state,
                session_id=sess.id,
                rounds=rounds,
                tail_index=tail_index,
                history_text=history_text,
            ),
            name=f"autoprune-compress-{rounds}",
        )
    except Exception as exc:
        _diagnose(
            state=state,
            level="warning",
            event_name="terminal.auto_compress_failed",
            message="Automatic compression failed",
            error=exc,
        )
        _static(
            renderable=f"[{t(role='error')}]✗ {tr(key='send.auto_compress_failed', error=str(exc))}[/{t(role='error')}]"
        )
