import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from uuid import uuid4

from necli.application.agent.context import use_agent_context
from necli.application.agent.lifecycle_operations import (
    partition_background_results,
    stop_background_subagent_tasks,
)
from necli.application.agent.requests import AgentRunRequest
from necli.application.agent.runner import AgentRun
from necli.application.agent.working import finish_working_round
from necli.application.attachment_context import append_attachment_context
from necli.application.frontend.dependencies import FrontendServices
from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.core.models.agent import UserRequest
from necli.core.models.telegram import IncomingDocument, IncomingMessage
from necli.core.ports.permission import PermissionPolicy
from necli.interfaces.shared.agent_queue import AgentQueue
from necli.interfaces.shared.telegram_documents import save_telegram_documents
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
        self._resume_queued = False
        self.queue = AgentQueue(
            run_turn=self._run_message, run_slash=self._run_action,
            localization=bridge.localization, diagnostics=services.diagnostics,
            is_waiting=self._is_waiting, on_telegram_start=bridge.clear_queued_message,
            on_error=bridge.report_turn_failure,
        )
        bridge.is_message_pending = self.queue.is_telegram_pending
        bridge.cancel_pending_message = self.queue.cancel_telegram
        bridge.cancel_active_turn = self._cancel_active_turn
        run.interaction_port = poll
        run.context.permission_policy = permission_policy
        run.context.history_compressor = self._compress_in_flight

    def _is_waiting(self) -> bool:
        """Keep pending input behind an uninterrupted automatic continuation"""
        return (
            self.run.context.waiting_for_background
            and self.services.settings.get(key="background_autoresume", default=True)
        )

    def _cancel_active_turn(self) -> None:
        """Cancel the model request without cancelling the queue"""
        if self._active_turn is not None and not self._active_turn.cancelling():
            self._active_turn.cancel()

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
            self._is_waiting()
            and not self.run.context.hard_interrupted
            and not self._resume_queued
            and not self.run.context.has_running_subagents()
            and self.background.has_pending_finished()
        ):
            self._resume_queued = True
            self.queue.submit_slash(text="background_resume")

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
                self.queue.submit_slash(text=action, urgent=action == "stop_background")
                continue

            self.queue.submit_telegram(
                text=message.text, images=message.images, message_id=message.message_id, documents=message.documents,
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
            try:
                self.services.sessions.save(session=self.run.session)
            finally:
                self.bridge.stop_typing()
                await self.bridge.end_turn(waiting=self._is_waiting())

            self._schedule_background_resume()

    async def _run_message(
        self, texts: list[str], images: list[bytes] | None = None, documents: tuple[IncomingDocument, ...] = (),
    ) -> None:
        """Save one incoming message and pass its attachments to the model"""
        text = "\n".join(texts)
        session = self.run.session
        sessions = self.services.sessions
        continuation = session.message_count > 0

        preview = text

        if not preview and documents:
            preview = ", ".join(document.name for document in documents)

        if not continuation:
            sessions.rename(session=session, user_text=preview)

        paths = []

        if images:
            directory = sessions.location(session=session, create=True) / "telegram_images"
            directory.mkdir(parents=True, exist_ok=True)

            for image in images:
                path = directory / f"{uuid4()}.jpg"
                path.write_bytes(data=image)
                paths.append(path)

        attachments = [
            {"path": str(path), "name": path.name, "mime": "image/jpeg", "is_image": True}
            for path in paths
        ]

        if documents:
            uploaded, document_paths = save_telegram_documents(
                documents=documents, directory=sessions.location(session=session, create=True) / "telegram_images",
            )
            attachments.extend(uploaded)
            paths.extend(document_paths)

        message = session.add_user_message(content=text, model=self.services.runtime.model_label, attachments=attachments)
        notice, notifications = "", []

        if not self.run.context.has_running_subagents() and self.background.has_pending_finished():
            notice, notifications = partition_background_results(results=self.background.drain(), context=self.run.context)

        events = ()

        if notice:
            events = (notice,)

        await self._execute_turn(request=AgentRunRequest(
            request=UserRequest(text=append_attachment_context(text=text, attachments=attachments), images=tuple(paths)),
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
