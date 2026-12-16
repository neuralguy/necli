import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace

from necli.application.agent.context import use_agent_context
from necli.application.agent.lifecycle_operations import (
    partition_background_results,
    stop_background_subagent_tasks,
)
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.runner import AgentRun
from necli.application.agent.working import finish_working_round
from necli.application.attachment_context import append_attachment_context, sync_image_descriptions
from necli.application.frontend.dependencies import FrontendServices
from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.core.models.agent import UserRequest
from necli.core.models.telegram import IncomingAttachment, IncomingMessage
from necli.core.ports.permission import PermissionPolicy
from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.telegram.bridge import TelegramBridge
from necli.interfaces.telegram.poll import TelegramPollInteraction
from necli.interfaces.telegram.presenter import TelegramEventHandler
from necli.interfaces.telegram.view_helpers import escape_html


class TelegramSession:
    """Own Telegram submissions and presentation for one persistent agent run"""

    def __init__(
        self, *, run: AgentRun, services: FrontendServices, maintenance: FrontendMaintenanceService,
        bridge: TelegramBridge, presenter: TelegramEventHandler, poll: TelegramPollInteraction,
        permission_policy: PermissionPolicy,
    ) -> None:
        """Bind the bot controls to the same queue and agent context"""
        self.run = run
        self.services = services
        self.maintenance = maintenance
        self.bridge = bridge
        self.presenter = presenter
        self.background = services.background
        self._active_turn: asyncio.Task | None = None
        self._active_turn_cancelled = False
        self._resume_queued = False
        self.queue = AgentQueue(
            run_turn=self._run_message, run_slash=self._run_action,
            localization=bridge.localization, diagnostics=services.diagnostics,
            is_waiting=self._is_waiting, on_telegram_start=bridge.begin_queued_message,
            on_error=bridge.report_queue_failure,
        )
        bridge.topic_busy = self._topic_busy
        bridge.is_message_pending = self.queue.is_telegram_pending
        bridge.cancel_pending_message = self.queue.cancel_telegram
        bridge.cancel_active_turn = self._cancel_active_turn
        run.interaction_port = poll
        run.context.permission_policy = permission_policy
        run.context.history_compressor = self._compress_in_flight

    def _topic_busy(self) -> bool:
        """Keep topic deletion outside active or pending agent work"""
        return self.queue.busy or bool(self.queue.pending) or self.bridge.agent_busy or self.background.running()

    def _is_waiting(self) -> bool:
        """Report whether the current round still owns the queue"""
        return self.run.context.waiting_for_background

    def _cancel_active_turn(self) -> None:
        """Cancel the model request without cancelling the queue"""
        if self._active_turn is not None and not self._active_turn_cancelled:
            self._active_turn_cancelled = self._active_turn.cancel()

    async def _detach_previous_session(self) -> None:
        """Stop previous-session work before using another conversation"""
        await stop_background_subagent_tasks(ctx=self.run.context)
        self.background.discard_delivery()
        finish_working_round(ctx=self.run.context, force=True, outcome="stopped")
        await self.bridge.end_turn()
        self.run.context.skills.reset()
        self.services.permissions.reset_session()

    def _schedule_background_resume(self) -> None:
        """Schedule one continuation for pending work without joining the user backlog"""
        if (
            not self._is_waiting()
            or self.run.context.hard_interrupted
            or self._resume_queued
            or self.run.context.has_running_subagents()
        ):
            return

        if self.background.has_pending_finished():
            if not self.services.settings.get(key="background_autoresume", default=True):
                return
        elif self.background.running():
            return

        self._resume_queued = True
        self.queue.submit_slash(text="background_resume", urgent=True)

    async def _watch_background(self, *, event: asyncio.Event) -> None:
        """Route background completions into the serial queue"""
        while True:
            await event.wait()
            self.background.clear_finish_event(force=True)
            self._schedule_background_resume()

    async def _read_messages(self, *, incoming: asyncio.Queue[IncomingMessage]) -> None:
        """Consume bot messages and control actions without terminal submissions"""
        while True:
            message = await incoming.get()

            if message.message_id is None and message.text.startswith("__tg_action__:"):
                action = message.text.split(":", 1)[1]
                self.queue.submit_slash(text=action, urgent=action in ("stop_background", "new_chat"))
                continue

            self.queue.submit_telegram(
                text=message.text, message_id=message.message_id, attachments=message.attachments,
                resume_wait=self.bridge.in_active_topic(message_id=message.message_id),
            )

            if message.message_id is not None:
                await self.bridge.schedule_queue_notice(message_id=message.message_id)

    async def _run_agent(self, *, request: AgentRunRequest, message_id: str | None, preview: str) -> None:
        """Publish the status header and execute with the Telegram event sink"""
        if message_id is not None:
            await self.bridge.begin_user_task(text=preview, session=self.run.session, message_id=message_id, model=self.run.model)

        await self.run.execute(request=replace(request, file_delivery=self.bridge))

    async def _execute_turn(self, *, request: AgentRunRequest, message_id: str | None = None, preview: str = "") -> None:
        """Present, execute and persist an interruptible turn"""
        self.bridge.begin_turn()
        context = self.run.context

        failed = False

        try:
            try:
                with use_agent_context(context=context):
                    self._active_turn = asyncio.create_task(
                        coro=self._run_agent(request=request, message_id=message_id, preview=preview),
                        name="telegram-agent-turn",
                    )

                    try:
                        await asyncio.wait(fs=(self._active_turn,))
                    except asyncio.CancelledError:
                        self.services.runtime.hard_stop()
                        self._cancel_active_turn()
                        await asyncio.gather(self._active_turn, return_exceptions=True)
                        self.bridge.finish_request_notice()
                        raise

                    if self._active_turn.cancelled():
                        self.bridge.finish_request_notice()
                    else:
                        self._active_turn.result()
            finally:
                self._active_turn = None
                self._active_turn_cancelled = False
                session = self.run.session
                sync_image_descriptions(
                    messages=session.active_messages, descriptions=self.run.conversation.session.image_description_cache,
                )
                self.services.sessions.save(session=session)
        except Exception as error:
            failed = True
            self.services.diagnostics.record(level="error", event_name="telegram.turn_failed", message="Telegram turn failed", values={"exception": error})
            self.bridge.report_turn_failure(error=error)
        finally:
            self.bridge.stop_typing()
            await self.bridge.end_turn(waiting=not failed and self._is_waiting())

        if not failed:
            self._schedule_background_resume()

    async def _run_message(
        self, texts: list[str], attachments: tuple[IncomingAttachment, ...] = (),
    ) -> None:
        """Save the caption and submit photos and file references"""
        text = "\n".join(texts)
        sessions = self.services.sessions
        topics = self.bridge.topics
        preview = text

        if not preview and attachments:
            preview = ", ".join(attachment.name for attachment in attachments)

        if topics is not None:
            thread = topics.thread.get()

            async with topics.lock:
                target = topics.prepare(thread=thread, preview=preview)

            if target.id != self.run.session.id:
                await self._detach_previous_session()
                await sessions.activate(agent_run=self.run, session=target)
                self.presenter.projection.reset_round()

        session = self.run.session
        continuation = session.message_count > 0

        if not continuation and topics is None:
            sessions.rename(session=session, user_text=preview)

        references = [attachment.to_history() for attachment in attachments]
        message = session.add_user_message(content=text, model=self.services.runtime.model_label, attachments=references)

        if not continuation and topics is not None:
            await topics.name_first_turn(thread=thread, session=session, preview=preview)

        notice, notifications = "", []

        if not self.run.context.has_running_subagents() and self.background.has_pending_finished():
            notice, notifications = partition_background_results(results=self.background.drain(), context=self.run.context)

        events = ()

        if notice:
            events = (notice,)

        await self._execute_turn(request=AgentRunRequest(
            request=UserRequest(
                text=append_attachment_context(text=text, attachments=references),
                images=tuple(attachment.path for attachment in attachments if attachment.is_image),
            ),
            is_continuation=continuation,
            runtime_events=events, background_notifications=notifications, event_sink=self.presenter,
        ), message_id=message.id, preview=preview)

    async def _compress_in_flight(self, *, text: str) -> str:
        """Persist the supplied summary without dropping the currently executing tool call"""
        conversation = self.run.conversation.session
        pending = ()

        if conversation.messages and getattr(conversation.messages[-1], "tool_calls", None):
            pending = (conversation.messages[-1],)

        session = await self.services.sessions.compress(
            agent_run=self.run, session=self.run.session, compressed_text=text,
            model=conversation.model_id, pending_messages=pending,
        )
        return session.latest_compression.summary

    async def _resume_background(self) -> None:
        """Deliver completed work through a continuation of the current turn"""
        self._resume_queued = False

        if not self._is_waiting() or self.run.context.hard_interrupted or self.run.context.has_running_subagents():
            return

        notice, notifications = partition_background_results(results=self.background.drain(), context=self.run.context)

        if not notice and not notifications:
            finish_working_round(ctx=self.run.context)
            await self.bridge.end_turn(waiting=self._is_waiting())
            return

        events = ()

        if notice:
            events = (notice,)

        await self._execute_turn(request=AgentRunRequest(
            request=UserRequest(text=""), is_continuation=True, background_resume=True,
            user_initiated=False, runtime_events=events, background_notifications=notifications,
            event_sink=self.presenter,
        ))

    async def _run_action(self, action: str) -> None:
        """Apply bot controls in the same serial queue as user turns"""
        name, _, placeholder = action.partition(":")

        if name == "background_resume":
            await self._resume_background()
        elif name == "stop_background":
            await self.services.runtime.stop_background_wait()
            await self.bridge.end_turn()
        elif name == "new_chat":
            await self._detach_previous_session()
            await self.services.sessions.new_chat(agent_run=self.run, working_dir=str(self.run.working_directory))
            self.bridge.send(text=self.bridge.localization.t(key="tgm.new_chat_done"))
        elif name == "switch_session":
            try:
                if placeholder != self.run.session.id:
                    self.services.sessions.save(session=self.run.session)
                    await self._detach_previous_session()
                    await self.services.sessions.switch_session(agent_run=self.run, session_id=placeholder)
            except Exception as error:
                self.services.diagnostics.record(level="warning", event_name="telegram.session.switch_failed", message="Не удалось переключить сессию из Telegram", values={"exception": error, "session_id": placeholder})
                self.bridge.send(text=self.bridge.localization.t(key="tgm.session_switch_failed"), bypass_silent=True)
                return

            self.presenter.projection.reset_round()
            self.bridge.send_session_history(session=self.run.session)
        elif name == "compress":
            if self.bridge.topics is not None:
                thread, _, placeholder = placeholder.partition(":")

                if self.bridge.topics.find(session_id=self.run.session.id) != int(thread):
                    await self.bridge.replace_message_text(message_id=int(placeholder), text=self.bridge.localization.t(key="tgm.topic_inactive"))
                    return

            source = self.maintenance.recap_source(session=self.run.session)
            result = self.bridge.localization.t(key="tgm.compress_failed")

            try:
                if source.strip():
                    text, model = await self.maintenance.generate_compression(history_text=source, action="compress")

                    if text.strip():
                        session = await self.services.sessions.compress(
                            agent_run=self.run, session=self.run.session, compressed_text=text, model=model,
                        )
                        result = session.latest_compression.summary
            finally:
                if placeholder:
                    await self.bridge.replace_message_text(message_id=int(placeholder), text=escape_html(value=result))
                else:
                    self.bridge.send(text=escape_html(value=result))

    async def serve(self) -> None:
        """Run until the bot disconnects or the service is cancelled"""
        connected, detail = await self.bridge.connect_pool()

        if not connected:
            raise ValueError(f"Telegram could not connect: {detail}")

        self.bridge.send(text=self.bridge.localization.t(key="tgm.agent_started"), bypass_silent=True)
        incoming = self.bridge.incoming_queue
        finish_event = self.background.get_finish_event()

        async with AsyncExitStack() as cleanup:
            cleanup.callback(
                lambda: self.bridge.send(text=self.bridge.localization.t(key="tgm.agent_stopped"), bypass_silent=True),
            )
            self.queue.start()
            cleanup.push_async_callback(self.queue.stop)
            tasks = (
                asyncio.create_task(coro=self._read_messages(incoming=incoming), name="telegram-input"),
                asyncio.create_task(coro=self._watch_background(event=finish_event), name="telegram-background"),
                asyncio.create_task(coro=self.bridge.wait_for_disconnect(), name="telegram-connection"),
            )

            try:
                done, _ = await asyncio.wait(fs=tasks, return_when=asyncio.FIRST_COMPLETED)

                for task in done:
                    task.result()

                raise ValueError("Telegram polling stopped")
            finally:
                for task in tasks:
                    task.cancel()

                await asyncio.gather(*tasks, return_exceptions=True)
