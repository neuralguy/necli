from __future__ import annotations

import asyncio
import html
import io
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, cast

try:
    from aiogram import Bot, Dispatcher, F, loggers
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.exceptions import (
        TelegramAPIError,
        TelegramNetworkError,
        TelegramRetryAfter,
        TelegramServerError,
    )
    from aiogram.types import (
        BotCommand,
        BufferedInputFile,
        FSInputFile,
        InputMediaPhoto,
        Message,
        ReplyParameters,
        Voice,
    )
except ModuleNotFoundError as exc:
    if exc.name != "aiogram" and not (exc.name or "").startswith("aiogram."):
        raise
    Bot = Dispatcher = F = None
    loggers = None
    DefaultBotProperties = ParseMode = None
    BotCommand = BufferedInputFile = FSInputFile = None
try:
    from chatgpt_md_converter.html_splitter import split_html_for_telegram
except ModuleNotFoundError as exc:
    if exc.name != "chatgpt_md_converter" and not (exc.name or "").startswith("chatgpt_md_converter."):
        raise
    split_html_for_telegram = None

from necli.application.frontend.dependencies import FrontendServices
from necli.application.sessions.session import Session
from necli.application.telegram_pool import TelegramPoolService
from necli.core.models.agent import ModelSelection
from necli.core.models.telegram import IncomingDocument, IncomingMessage
from necli.core.models.tools import ToolCall, ToolResult
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.telegram_pool import TelegramLease
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.event_mirror import (
    format_assistant,
    format_provider_status,
    format_reasoning,
    format_task_status,
    format_turn_failure,
    task_status_header,
    task_tool_entry,
)
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.session_history import session_history, task_preview_path
from necli.interfaces.telegram.view_helpers import escape_html, fit_head

if loggers is not None:
    loggers.dispatcher.disabled = True

_SEND_INTERVAL = 0.2


class TelegramBridge:
    """Own the Telegram bot, dispatcher, queues, and background tasks"""

    def __init__(
        self, *, services: FrontendServices, localization: Localization, diagnostics: DiagnosticSink,
        pool: TelegramPoolService | None = None, read_document: Callable[..., IncomingDocument] | None = None,
        transcribe_voice: Callable[..., Awaitable[str]] | None = None,
        run_shell: Callable[[str], Awaitable[ToolResult]] | None = None,
    ) -> None:
        """Initialize inactive transport state with injected dependencies"""
        self.services = services
        self.localization = localization
        self.diagnostics = diagnostics
        self.pool = pool
        self._read_document = read_document
        self._transcribe_voice = transcribe_voice
        self._run_shell = run_shell
        self._shell_tasks: set[asyncio.Task] = set()
        self._lease: TelegramLease | None = None
        self._pool_lock = asyncio.Lock()
        self.on_disconnect = None
        self.on_connect = None
        self.can_switch = None
        self.enabled = bool(services.settings.get(key="telegram_enabled", default=False))
        self.pool_status = "tg.pool_disabled"
        self._bot: Bot | None = None
        self._dp: Dispatcher | None = None
        self._polling_task: asyncio.Task | None = None
        self._sender_task: asyncio.Task | None = None
        self._send_queue: asyncio.Queue | None = None
        self._streams: dict[str, dict] = {}
        self._request_notice: dict | None = None
        self._silent_buffer: list[tuple[str, object | None]] = []
        self._silent_answer: str | None = None
        self.incoming_queue: asyncio.Queue | None = None
        self._chat_id: int | None = None
        self._running = False
        self._stopping = False
        self._lock = asyncio.Lock()
        self._typing_task: asyncio.Task | None = None
        self._typing_requested = False
        self._typing_cancelling = False
        self._typing_scopes: dict[object, int | None] = {}
        self._typing_retry_at = 0.0
        self._text_parts_task: asyncio.Task | None = None
        self._task_status_task: asyncio.Task | None = None
        self._task_status_message_id: int | None = None
        self._task_status_text = ""
        self._task_status_model: ModelSelection | None = None
        self._task_preview_path: Path | None = None
        self._task_status_data = self._empty_task_status_data()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._command_handlers: dict = {}
        self._callback_handler = None
        self._button_aliases: dict[str, str] = {}
        self._text_listener = None
        self._photo_handler = None
        self._document_groups: dict[str, list] = {}
        self.agent_busy: bool = False
        self._pending_approvals: dict = {}
        self.is_message_pending = None
        self.cancel_pending_message = None
        self._queue_notices: dict[int, int] = {}
        self._queue_notice_tasks: set[asyncio.Task] = set()
        self.cancel_active_turn: Callable[[], None] | None = None
        self.turn_generation = 0

    @property
    def is_running(self) -> bool:
        """Report whether the transport accepts work"""
        return self._running

    @property
    def chat_id(self) -> int | None:
        """Return the configured Telegram chat identifier"""
        return self._chat_id

    @property
    def active_bot_id(self) -> int | None:
        """Return the currently reserved shared bot identity"""

        if self._lease is not None:
            return self._lease.bot.bot_id

        return None

    async def connect_pool(self, *, bot_id: int | None = None) -> tuple[bool, str]:
        """Claim a free bot before starting or switching its transport"""

        async with self._pool_lock:
            if self.pool is None:
                raise RuntimeError("Telegram pool is not composed")

            if self.is_running and (bot_id is None or bot_id == self.active_bot_id):
                return True, self.pool_status

            if self.can_switch is not None and not self.can_switch():
                raise RuntimeError(self.localization.t(key="tg.pool_busy"))

            if self.agent_busy or self._pending_approvals:
                raise RuntimeError(self.localization.t(key="tg.pool_busy"))

            entries = self.pool.list_bots()

            if bot_id is not None:
                entries = [entry for entry in entries if entry.bot.bot_id == bot_id]

            for entry in entries:
                if entry.bot.chat_id is None:
                    continue

                lease = self.pool.acquire(bot_id=entry.bot.bot_id)

                if lease is None:
                    continue

                adopted = False

                try:
                    if Bot is None:
                        raise RuntimeError("Telegram transport dependency is unavailable")

                    candidate = Bot(token=lease.bot.token)

                    try:
                        me = await candidate.get_me()
                    finally:
                        await candidate.session.close()

                    if me.id != lease.bot.bot_id:
                        raise RuntimeError("Bot identity does not match its token")

                    if self.can_switch is not None and not self.can_switch():
                        raise RuntimeError(self.localization.t(key="tg.pool_busy"))

                    if self.agent_busy or self._pending_approvals:
                        raise RuntimeError(self.localization.t(key="tg.pool_busy"))

                    await self.stop()
                    self._lease = lease
                    adopted = True
                    started, info = await self.start(token=lease.bot.token, chat_id=lease.bot.chat_id)

                    if not started:
                        await self.stop()
                        self.pool_status = info
                        return False, info

                    if self.on_connect is not None:
                        await self.on_connect()

                    lease.set_state(state="running")
                    self.pool_status = info
                    return True, info
                except BaseException:
                    if adopted:
                        await self.stop()

                    if not self.is_running:
                        self.pool_status = "tg.pool_stopped"

                    raise
                finally:
                    if not adopted:
                        lease.release()

            return False, self.localization.t(key="tg.pool_no_free")

    async def set_enabled(self, *, enabled: bool) -> tuple[bool, str]:
        """Apply enablement only to this instance and persist the startup preference"""
        self.enabled = enabled
        self.services.settings.set_value(key="telegram_enabled", value=enabled)

        if enabled:
            started, info = await self.connect_pool()

            if not started:
                self.pool_status = info

            return started, info

        async with self._pool_lock:
            await self.stop()
            self.pool_status = "tg.pool_disabled"

        return True, self.localization.t(key=self.pool_status)

    async def start(self, token: str, chat_id: int) -> tuple[bool, str]:
        """Connect the bot and start polling and queued delivery"""
        if self.pool is not None and (self._lease is None or self._lease.bot.token != token or self._lease.bot.chat_id != chat_id):
            raise RuntimeError("Bot transport requires an exclusive pool reservation")

        if Bot is None or split_html_for_telegram is None:
            missing = "aiogram" if Bot is None else "chatgpt-md-converter"
            error = RuntimeError(f"Telegram support requires {missing}")
            self.diagnostics.record(
                level="warning",
                event_name="telegram.bot.init_failed",
                message=f"Telegram bot initialization failed: {error}",
                values={"exception": error},
            )
            return False, f"connection error: {error}"

        async with self._lock:
            if self._running:
                return True, "already running"

            try:
                self._bot = Bot(
                    token=token,
                    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
                )
                me = await self._bot.get_me()

                if self._lease is not None and me.id != self._lease.bot.bot_id:
                    raise RuntimeError("Bot identity does not match its reservation")

                await self._bot.delete_webhook(drop_pending_updates=True)
                self.diagnostics.record(
                    level="info",
                    event_name="telegram.bot.connected",
                    message="Telegram bot connected",
                    values={"username": me.username, "bot_id": me.id},
                )
            except Exception as error:
                self.diagnostics.record(
                    level="warning",
                    event_name="telegram.bot.init_failed",
                    message=f"Telegram bot initialization failed: {error}",
                    values={"exception": error},
                )

                if self._bot is not None:
                    await self._bot.session.close()

                self._bot = None
                return False, f"connection error: {error}"

            self._chat_id = chat_id
            self._dp = Dispatcher()
            self._send_queue = asyncio.Queue()
            self.incoming_queue = asyncio.Queue(maxsize=1000)

            target_chat = self._chat_id

            async def accept_message(*, message: Message, text: str, combined: bool = False) -> None:
                """Route a complete submission to controls or to the agent queue"""
                if message.photo is not None and self._photo_handler is not None:
                    try:
                        if await self._photo_handler(message):
                            return
                    except Exception as error:
                        self.diagnostics.record(
                            level="warning",
                            event_name="telegram.photo_handler.failed",
                            message=f"Telegram photo handler failed: {error}",
                            values={"exception": error},
                        )
                        await self.send_immediate(text=html.escape(s=self.localization.t(key="tgm.photo_download_failed"), quote=False))
                        return

                source_messages = [message]

                if message.document is not None and message.media_group_id is not None:
                    group_id = message.media_group_id

                    if group_id in self._document_groups:
                        self._document_groups[group_id].append(message)
                        return

                    self._document_groups[group_id] = source_messages

                    try:
                        await asyncio.sleep(delay=0.4)
                    finally:
                        del self._document_groups[group_id]

                    source_messages.sort(key=lambda item: item.message_id)
                    message = source_messages[0]
                    captions = (item.caption.strip() for item in source_messages if item.caption)
                    text = "\n".join(filter(None, captions))

                images = []
                documents = ()

                if message.photo:
                    try:
                        images.append(await self.download_photo(message=message))
                    except Exception:
                        await self.send_immediate(text=html.escape(s=self.localization.t(key="tgm.photo_download_failed"), quote=False))
                        return

                    if not text:
                        text = "[image]"

                elif message.document is not None and message.animation is None and self._read_document is not None:
                    try:
                        documents = tuple([await self._download_document(document=item.document) for item in source_messages])
                    except Exception as error:
                        self.diagnostics.record(
                            level="warning", event_name="telegram.document.read_failed",
                            message="Telegram document could not be read", values={"exception": error},
                        )
                        await self.send_immediate(text=html.escape(s=self.localization.t(key="tgm.document_read_failed"), quote=False))
                        return
                elif message.voice is not None and self._transcribe_voice is not None:
                    transcript = await self._voice_text(message=message, voice=message.voice)

                    if not transcript:
                        return

                    text = "\n\n".join(filter(None, (text, transcript)))

                    if text.startswith("/"):
                        text = f"{self.localization.t(key='tgm.voice_transcript')}: {text}"
                elif any(getattr(message, name, None) for name in (
                    "document", "audio", "voice", "video", "video_note", "animation", "sticker"
                )):
                    await self.send_immediate(text=html.escape(s=self.localization.t(key="tgm.attachment_unsupported"), quote=False))
                    return

                if not text and not documents:
                    return

                accepts_controls = not documents and message.voice is None

                if accepts_controls:
                    text = self._button_aliases.get(text.lower(), text)

                listener = self._text_listener

                if listener is not None and accepts_controls:
                    try:
                        if await listener(text=text, message_id=message.message_id):
                            return
                    except Exception as error:
                        self.diagnostics.record(
                            level="error",
                            event_name="telegram.text_listener.failed",
                            message="Telegram text listener failed",
                            values={"exception": error},
                        )

                run_shell = self._run_shell
                if (
                    run_shell is not None and text.startswith("!") and message.text is not None
                    and message.forward_origin is None and message.via_bot is None
                    and message.from_user is not None and not message.from_user.is_bot
                ):
                    command = message.text.lstrip()[1:]
                    if self._stopping or not command.strip():
                        return

                    if message.chat.type != "private":
                        await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.shell_private_only")))
                    elif combined:
                        await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.shell_single_message")))
                    else:
                        task = asyncio.create_task(
                            coro=self._reply_to_shell(command=command, run_shell=run_shell),
                            name="telegram-shell",
                        )
                        self._shell_tasks.add(task)
                        task.add_done_callback(self._shell_tasks.discard)

                    return

                if accepts_controls and text.startswith("/"):
                    parts = text.split(maxsplit=1)
                    command = parts[0].split("@")[0].lower()

                    if len(parts) > 1:
                        argument = parts[1]
                    else:
                        argument = ""

                    handler = self._command_handlers.get(command)

                    if handler is not None:
                        try:
                            await handler(argument, message)
                        except Exception as error:
                            self.diagnostics.record(
                                level="warning",
                                event_name="telegram.command.failed",
                                message=f"Telegram command {command} failed: {error}",
                                values={"command": command, "exception": error},
                            )
                            await self.send_immediate(
                                text=(
                                    f"❌ <i>cmd {html.escape(s=command, quote=False)}: "
                                    f"{html.escape(s=str(error), quote=False)}</i>"
                                )
                            )
                        return

                if message.from_user is None:
                    user_id = 0
                    username = ""
                else:
                    user_id = message.from_user.id
                    username = message.from_user.username or ""

                await cast(asyncio.Queue, self.incoming_queue).put(
                    IncomingMessage(
                        text=text,
                        chat_id=message.chat.id,
                        user_id=user_id,
                        username=username,
                        images=images,
                        message_id=message.message_id,
                        documents=documents,
                    )
                )
                self.diagnostics.record(
                    level="info",
                    event_name="telegram.input.received",
                    message="Telegram input received",
                    values={"text": text[:80]},
                )

            text_parts: list[Message] = []

            async def flush_text_parts() -> None:
                """Submit the collected text under the first part's message ID"""
                self._text_parts_task = None
                first = text_parts[0]
                messages = tuple(text_parts)
                text_parts.clear()
                text = "\n".join(cast(str, part.text) for part in messages)

                if len(messages) > 1 and len(text) > 4096:
                    await accept_message(message=first, text=text, combined=True)
                else:
                    for part in messages:
                        await accept_message(message=part, text=cast(str, part.text).strip())

            async def wait_for_text_parts() -> None:
                """Allow successive text fragments to arrive before submission"""
                await asyncio.sleep(delay=0.4)
                await flush_text_parts()

            @self._dp.message(F.chat.id == target_chat)
            async def _on_msg(message: Message) -> None:
                """Collect likely client-split text without joining ordinary short messages"""
                text = (message.text or message.caption or "").strip()
                plain_text = (
                    message.text is not None and bool(text) and not text.startswith("/")
                    and text.lower() not in self._button_aliases
                )
                likely_has_continuation = plain_text and len(cast(str, message.text)) >= 2048

                if self._text_parts_task is not None:
                    previous = text_parts[-1]
                    self._text_parts_task.cancel()

                    if (
                        plain_text and not (self._run_shell is not None and text.startswith("!"))
                        and message.message_id == previous.message_id + 1
                        and message.from_user == previous.from_user
                        and message.message_thread_id == previous.message_thread_id
                    ):
                        text_parts.append(message)

                        if likely_has_continuation:
                            self._text_parts_task = asyncio.create_task(coro=wait_for_text_parts(), name="tg-text-parts")
                        else:
                            await flush_text_parts()

                        return

                    await flush_text_parts()

                if likely_has_continuation:
                    text_parts.append(message)
                    self._text_parts_task = asyncio.create_task(coro=wait_for_text_parts(), name="tg-text-parts")
                    return

                await accept_message(message=message, text=text)

            @self._dp.callback_query(F.message.chat.id == target_chat)
            async def _on_cb(cb):  # type: ignore[no-redef]
                """Handle one accepted Telegram callback"""
                data = cb.data or ""

                if data.startswith("queue:cancel:"):
                    await self.cancel_queued_message(callback_query=cb)
                    return

                if data.startswith(("approve:", "deny:")):
                    await self._resolve_approval(data=data, cb=cb)
                    return

                handler = self._callback_handler

                if handler is not None:
                    try:
                        await handler(data, cb)
                    except Exception as error:
                        self.diagnostics.record(
                            level="warning",
                            event_name="telegram.callback.failed",
                            message=f"Telegram callback {data} failed: {error}",
                            values={"callback": data, "exception": error},
                        )
                        await self.answer_callback(
                            callback_query=cb, text=f"Error: {error}",
                            show_alert=True,
                        )
                else:
                    await cb.answer()

            self._running = True
            self._loop = asyncio.get_running_loop()
            self._polling_task = asyncio.create_task(
                coro=self._run_polling(),
                name="tg-polling",
            )
            self._sender_task = asyncio.create_task(
                coro=self._run_sender(),
                name="tg-sender",
            )
            return True, f"@{me.username}"

    async def wait_for_disconnect(self) -> None:
        """Wait for this connection to stop without cancelling its cleanup"""
        if self._polling_task is not None:
            await asyncio.shield(arg=self._polling_task)

    async def _run_polling(self) -> None:
        """Run aiogram polling until cancellation or failure"""
        try:
            await cast(Dispatcher, self._dp).start_polling(
                cast(Bot, self._bot),
                handle_signals=False,
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.polling.crashed",
                message=f"Telegram polling crashed: {error}",
                values={"exception": error},
            )
            self._running = False
        finally:
            if self._polling_task is asyncio.current_task():
                self._polling_task = None
                await self.stop()
                self.pool_status = "tg.pool_stopped"

    async def _run_sender(self) -> None:
        """Deliver messages from the outbound queue"""
        while self._running:
            queue = self._send_queue

            if queue is None:
                break

            item = await queue.get()

            if item is None or not self._running or self._bot is None:
                break

            try:
                if isinstance(item, dict):
                    await self._deliver_stream(item=item)
                else:
                    text, reply_markup = item
                    await self._bot_send(text=text, reply_markup=reply_markup)
            except Exception as error:
                self.diagnostics.record(
                    level="warning",
                    event_name="telegram.send.item_failed",
                    message="Telegram queued item could not be delivered",
                    values={"exception": error},
                )

    @property
    def is_silent_turn(self) -> bool:
        """Report whether the active turn is buffering outbound messages"""
        return self.agent_busy and bool(self.services.settings.get(key="telegram_silent_mode", default=False))

    @property
    def silent_tool_dump(self) -> bool:
        """Report whether silent delivery includes individual tool results"""
        return bool(self.services.settings.get(key="telegram_silent_tool_dump", default=True))

    def set_silent_tool_dump(self, enabled: bool) -> None:
        """Persist the tool delivery choice and discard any suppressed tool results"""
        self.services.settings.set_value(key="telegram_silent_tool_dump", value=enabled)

        if not enabled:
            self._silent_buffer.clear()

    def begin_turn(self) -> None:
        """Mark the start of a turn that may buffer outbound messages"""
        self.finish_request_notice()
        self.turn_generation += 1
        self.agent_busy = True

    async def begin_user_task(self, *, text: str, session: Session, message_id: str, model: ModelSelection) -> None:
        """Start a task status message and associate its snapshot with the archived prompt"""
        await self.begin_task_status(text=task_status_header(text=text), model=model)
        directory = self.services.sessions.location(session=session)
        self._task_preview_path = task_preview_path(directory=directory, message_id=message_id)

    async def begin_task_status(self, text: str, *, model: ModelSelection | None = None) -> None:
        """Send and periodically refresh the active task status message"""
        if self._task_status_task is not None:
            self._task_status_task.cancel()

            try:
                await self._task_status_task
            except asyncio.CancelledError:
                pass

            self._task_status_task = None

        self._task_preview_path = None
        self._task_status_text = text
        self._task_status_model = model
        self._task_status_data = self._empty_task_status_data()

        if model is not None:
            provider = self.services.providers.get_provider(provider_id=model.provider_id)

            if provider is not None and provider.can_refresh_authenticated_usage:
                self.services.providers.schedule_usage_refresh(provider_id=model.provider_id)

            status = format_provider_status(providers=self.services.providers, provider=provider, model=model, localization=self.localization)

            if status:
                text = f"{text}\n{status}"

        self._task_status_message_id = await self.send_immediate(text=text)

        if self._task_status_message_id is not None:
            await self.pin_message_by_id(message_id=self._task_status_message_id)

            self._task_status_task = asyncio.create_task(
                coro=self._run_task_status_updates(),
                name="tg-task-status",
            )

    def _empty_task_status_data(self) -> dict:
        """Return a fresh accumulator for the active task status message"""
        return {
            "requests": 0,
            "input_tokens": 0,
            "cache_tokens": 0,
            "output_tokens": 0,
            "history": [],
        }

    def update_task_status(
        self,
        *,
        request: bool = False,
        input_tokens: int = 0,
        cache_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Record request and token counters for the next Telegram refresh"""
        if request:
            self._task_status_data["requests"] += 1

        self._task_status_data["input_tokens"] += input_tokens
        self._task_status_data["cache_tokens"] += cache_tokens
        self._task_status_data["output_tokens"] += output_tokens

    def record_tool_result(
        self,
        call: ToolCall | None,
        result: ToolResult,
    ) -> None:
        """Append a finished tool call to the task status history"""
        self._task_status_data["history"].append(task_tool_entry(call=call, result=result))

    def _task_status_summary(self) -> str:
        """Build the active task status message text with the injected language"""
        data = self._task_status_data
        model = self._task_status_model
        status = ""

        if model is not None:
            providers = self.services.providers
            provider = providers.get_provider(provider_id=model.provider_id)
            status = format_provider_status(providers=providers, provider=provider, model=model, localization=self.localization)

        return format_task_status(
            header=self._task_status_text, requests=data["requests"], input_tokens=data["input_tokens"],
            cache_tokens=data["cache_tokens"], output_tokens=data["output_tokens"], history=data["history"],
            localization=self.localization, provider_status=status,
        )

    async def _run_task_status_updates(self) -> None:
        """Refresh the active task status message at a fixed interval"""
        try:
            while self._task_status_message_id is not None:
                await asyncio.sleep(delay=2.0)
                await self.edit_message_text_by_id(
                    message_id=self._task_status_message_id,
                    text=self._task_status_summary(),
                )
        except asyncio.CancelledError:
            raise

    async def end_turn(self, waiting: bool = False) -> None:
        """Mark turn completion and defer buffered delivery while background work runs"""
        if waiting:
            return

        if self._task_status_task is not None:
            self._task_status_task.cancel()

            try:
                await self._task_status_task
            except asyncio.CancelledError:
                pass

        self._task_status_task = None

        if self._task_status_message_id is not None or self._task_preview_path is not None:
            summary = split_html_for_telegram(text=self._task_status_summary())[0]

            if self._task_preview_path is not None:
                try:
                    self._task_preview_path.parent.mkdir(parents=True, exist_ok=True)
                    self._task_preview_path.write_text(data=summary, encoding="utf-8")
                except OSError as error:
                    self.diagnostics.record(level="warning", event_name="telegram.task_preview.save_failed", message="Could not save Telegram task preview", values={"exception": error})

            if self._task_status_message_id is not None:
                await self.edit_message_text_by_id(message_id=self._task_status_message_id, text=summary)

        self._task_preview_path = None

        self._task_status_message_id = None
        self._task_status_model = None
        self._task_status_data = self._empty_task_status_data()
        self._streams.clear()
        self.agent_busy = False
        await self._flush_silent_buffer()

    async def set_silent_mode(self, enabled: bool) -> None:
        """Persist silent mode and release buffered messages when disabling it"""
        self.services.settings.set_value(key="telegram_silent_mode", value=enabled)

        if not enabled:
            await self._flush_silent_buffer()

    async def _flush_silent_buffer(self) -> None:
        """Queue buffered tool results followed by the final answer"""
        answer, self._silent_answer = self._silent_answer, None
        queue = self._send_queue

        if queue is None:
            self._silent_buffer.clear()
            return

        pending = self._silent_buffer
        self._silent_buffer = []

        for item in pending:
            await queue.put(item)

        if answer is not None:
            await queue.put(item=(answer, None))

    async def stop(self) -> None:
        """Stop background work and release transport resources"""
        async with self._lock:
            if not self._running and self._bot is None and self._lease is None:
                return

            self._stopping = True
            polling_task = self._polling_task
            self._polling_task = None
            typing_task = self._typing_task
            self._sync_typing()

            if typing_task is not None:
                await asyncio.gather(typing_task, return_exceptions=True)

            self._typing_requested = False
            self._typing_scopes.clear()
            self._typing_retry_at = 0.0

            try:
                if self._dp is not None:
                    await self._dp.stop_polling()
            except Exception as error:
                self.diagnostics.record(
                    level="debug",
                    event_name="telegram.polling.stop_failed",
                    message="Telegram polling stop failed",
                    values={"exception": error},
                )

            queue = self._send_queue
            sender = self._sender_task

            if queue is not None and self._bot is not None and sender is not None and not sender.done():
                self._running = True
                queue.put_nowait(item=None)

                try:
                    await asyncio.wait_for(fut=asyncio.shield(arg=sender), timeout=5.0)
                except Exception as error:
                    self.diagnostics.record(
                        level="warning",
                        event_name="telegram.send_queue.drain_failed",
                        message="Telegram queued output could not be fully delivered during shutdown",
                        values={"exception": error, "queued": queue.qsize()},
                    )
            elif queue is not None and not queue.empty():
                self.diagnostics.record(
                    level="warning",
                    event_name="telegram.send_queue.drain_failed",
                    message="Telegram queued output could not be delivered during shutdown",
                    values={"queued": queue.qsize()},
                )

            if self._silent_buffer or self._silent_answer is not None:
                self.diagnostics.record(
                    level="warning",
                    event_name="telegram.silent_buffer.discarded",
                    message="Telegram silent output discarded during shutdown",
                    values={"count": len(self._silent_buffer) + int(self._silent_answer is not None)},
                )

            self._running = False

            for task in (
                polling_task,
                self._sender_task,
                self._text_parts_task,
                self._task_status_task,
            ):
                if task and not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception as error:
                        self.diagnostics.record(
                            level="debug",
                            event_name="telegram.task.stop_failed",
                            message="Telegram task stop failed",
                            values={"exception": error},
                        )
            if self._dp is not None:
                update_tasks = tuple(self._dp._handle_update_tasks)

                for task in update_tasks:
                    task.cancel()

                if update_tasks:
                    results = await asyncio.gather(*update_tasks, return_exceptions=True)

                    for result in results:
                        if isinstance(result, Exception):
                            self.diagnostics.record(level="warning", event_name="telegram.update.stop_failed", message=str(result), values={})

            shell_tasks = tuple(self._shell_tasks)
            for task in shell_tasks:
                task.cancel()

            if shell_tasks:
                await asyncio.gather(*shell_tasks, return_exceptions=True)

            self._text_parts_task = None
            self._task_status_task = None
            self._task_status_message_id = None
            self._task_status_model = None
            self._task_preview_path = None

            if self._bot is not None:
                try:
                    await self._bot.session.close()
                except Exception as error:
                    self.diagnostics.record(
                        level="debug",
                        event_name="telegram.bot.session_close_failed",
                        message="Telegram bot session close failed",
                        values={"exception": error},
                    )
            self._polling_task = None
            self._sender_task = None
            self._bot = None
            self._dp = None
            self._send_queue = None
            self._streams.clear()
            self._request_notice = None
            self._silent_buffer = []
            self._silent_answer = None
            self.agent_busy = False
            self._stopping = False
            self.incoming_queue = None
            notice_tasks = tuple(self._queue_notice_tasks)

            for task in notice_tasks:
                task.cancel()

            if notice_tasks:
                await asyncio.gather(*notice_tasks, return_exceptions=True)

            self._queue_notices.clear()
            self._command_handlers = {}
            self._callback_handler = None
            self._button_aliases = {}
            self._text_listener = None
            self._photo_handler = None

            for _approval_id, (future, _message_id) in list(self._pending_approvals.items()):
                if not future.done():
                    try:
                        future.set_result(None)
                    except Exception as error:
                        self.diagnostics.record(
                            level="debug",
                            event_name="telegram.approval.cancel_failed",
                            message="Telegram pending approval cancellation failed",
                            values={"exception": error},
                        )
            self._pending_approvals = {}
            self._loop = None
            self._chat_id = None

            try:
                if self.on_disconnect is not None:
                    await self.on_disconnect()
            finally:
                if self._lease is not None:
                    self._lease.release()
                    self._lease = None

            self.diagnostics.record(
                level="info",
                event_name="telegram.bridge.stopped",
                message="Telegram bridge stopped",
                values={},
            )

    def send(self, text: str, reply_markup=None, *, bypass_silent: bool = False, tool_result: bool = False) -> None:
        """Queue a message or retain a tool result for silent delivery"""

        if not self._running or self._stopping or self._send_queue is None:
            return

        if not text or not text.strip():
            return

        if self.is_silent_turn and not bypass_silent:
            if tool_result and self.silent_tool_dump:
                self._silent_buffer.append((text, reply_markup))

            return

        self._send_queue.put_nowait(item=(text, reply_markup))

    def buffer_silent_answer(self, text: str, *, cancelled: bool) -> None:
        """Retain the final answer or the partial text of an interrupted stream"""
        if cancelled and text == "[Interrupted]":
            if self._silent_answer is not None:
                return

            text = ""

        self._silent_answer = format_assistant(text=text, cancelled=cancelled, settings=self.services.settings)

    def send_session_history(self, *, session: Session) -> None:
        """Confirm the active session and queue one message per replayed prompt or answer"""
        pairs = session_history(
            session=session, directory=self.services.sessions.location(session=session),
            settings=self.services.settings, localization=self.localization,
        )

        if not pairs:
            title = escape_html(value=session.title or session.id)
            self.send(text=self.localization.t(key="tgm.session_switched", title=title), bypass_silent=True)

        for preview, answer in pairs:
            chunks = split_html_for_telegram(text=answer, max_length=4095)
            first = chunks[0]

            if len(chunks) > 1:
                first += "…"

            self.send(text=split_html_for_telegram(text=preview)[0], bypass_silent=True)
            self.send(text=first, bypass_silent=True)

    def stream_text(self, text: str, *, kind: Literal["answer", "reasoning"] = "answer") -> None:
        """Coalesce model snapshots into one queued update per message"""
        if not text.strip() or not self._running or self._stopping or self._send_queue is None or self.is_silent_turn:
            return

        if kind == "reasoning" and "answer" in self._streams and "reasoning" not in self._streams:
            return

        state = self._streams.setdefault(kind, {"text": "", "message_id": None, "pending": False})
        self._queue_preview(state=state, text=text, kind=kind)

    def _queue_preview(self, *, state: dict, text: str, kind: str) -> None:
        """Queue one update for the most recent snapshot of an editable message"""
        state["text"] = text

        if not state["pending"]:
            state["pending"] = True
            self._send_queue.put_nowait(item={"state": state, "final": False, "kind": kind})

    def show_request_retry(self, *, attempt: int, total: int) -> None:
        """Show the current model retry in one message, even in silent mode"""
        if not self._running or self._stopping or self._send_queue is None:
            return

        if self._request_notice is None:
            self._request_notice = {"text": "", "message_id": None, "pending": False}

        self._queue_preview(
            state=self._request_notice, kind="notice",
            text=self.localization.t(key="tgm.model_retry", attempt=attempt, total=total),
        )

    def finish_request_notice(self, *, text: str | None = None) -> None:
        """Remove a recovered retry notice or replace it with a lasting error"""
        state, self._request_notice = self._request_notice, None

        if self._stopping or self._send_queue is None:
            return

        if text is not None:
            text = escape_html(value=text)

        if state is not None:
            self._send_queue.put_nowait(item={"state": state, "final": True, "text": text})
        elif text is not None:
            self.send(text=text, bypass_silent=True)

    def report_turn_failure(self, error: Exception) -> None:
        """Show the final reason without exposing the provider response or credentials"""
        self.finish_request_notice(text=format_turn_failure(
            error=error, localization=self.localization, model_request=self._request_notice is not None,
        ))

    def finish_stream(self, text: str | None, *, reasoning: str | None = None) -> bool:
        """Finalize reasoning before the answer, reusing its slot when reasoning arrived late"""
        thinking = self._streams.pop("reasoning", None)
        answer = self._streams.pop("answer", None)

        if self._stopping or self._send_queue is None:
            return False

        if thinking is not None:
            self._send_queue.put_nowait(item={"state": thinking, "final": True, "text": reasoning})
        elif reasoning is not None:
            if answer is not None:
                self._send_queue.put_nowait(item={"state": answer, "final": True, "text": reasoning})
                return False

            self.send(text=reasoning)

        if answer is None:
            return False

        self._send_queue.put_nowait(item={"state": answer, "final": True, "text": text})
        return True

    async def _deliver_stream(self, item: dict) -> None:
        """Deliver a preview or its authoritative final rendering"""
        state = item["state"]

        if item["final"]:
            text = item["text"]

            if state["message_id"] is not None:
                if text:
                    await self.replace_message_text(message_id=state["message_id"], text=text)
                else:
                    try:
                        await self._bot.delete_message(chat_id=self._chat_id, message_id=state["message_id"])
                    except Exception as error:
                        self.diagnostics.record(level="warning", event_name="telegram.stream.delete_failed", message="Telegram preview deletion failed", values={"exception": error})
            elif text:
                await self._bot_send(text=text)

            return

        state["pending"] = False
        if item["kind"] == "reasoning":
            text = format_reasoning(text=state["text"])
        else:
            text = html.escape(s=state["text"], quote=False)

        chunk = split_html_for_telegram(text=text)[0]

        if state["message_id"] is None:
            state["message_id"] = await self._bot_send(text=chunk)
        else:
            await self.edit_message_text_by_id(message_id=state["message_id"], text=chunk)
            await asyncio.sleep(delay=_SEND_INTERVAL)

    def can_send_files(self) -> bool:
        """Report whether the current bot can deliver files to its authorized chat"""
        return self._running and not self._stopping and self._bot is not None and self._chat_id is not None

    async def send_files(self, *, paths: list[Path], as_photo: bool) -> list[int]:
        """Upload a document, single photo or album to the authorized chat"""
        if not self.can_send_files():
            raise RuntimeError("Telegram bot is not connected")

        bot = cast(Bot, self._bot)
        chat_id = cast(int, self._chat_id)

        try:
            if as_photo and len(paths) > 1:
                messages = await bot.send_media_group(
                    chat_id=chat_id, media=[InputMediaPhoto(media=FSInputFile(path=path)) for path in paths],
                )
            elif as_photo:
                messages = [await bot.send_photo(chat_id=chat_id, photo=FSInputFile(path=paths[0]))]
            else:
                messages = [await bot.send_document(chat_id=chat_id, document=FSInputFile(path=paths[0]))]
        except TelegramNetworkError as error:
            raise RuntimeError("Telegram did not confirm delivery due to a network error. Check the chat before retrying") from error
        except TelegramAPIError as error:
            raise RuntimeError(error.message) from error

        if len(messages) != len(paths):
            raise RuntimeError("Telegram returned an unexpected number of message IDs. Check the chat before retrying")

        return [message.message_id for message in messages]

    async def send_photo(self, image: bytes, caption: str = "") -> int | None:
        """Send one in-memory photo and return its message identifier"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return None

        try:
            message = await bot.send_photo(
                chat_id=self._chat_id,
                photo=BufferedInputFile(file=image, filename="screen.png"),
                caption=caption or None,
            )
            return message.message_id
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.photo.send_failed",
                message=f"Telegram photo send failed: {error}",
                values={"exception": error},
            )
            return None

    def register_command(self, cmd: str, handler) -> None:
        """Register a slash-command handler"""

        if not cmd.startswith("/"):
            cmd = f"/{cmd}"

        self._command_handlers[cmd.lower()] = handler

    def register_button_aliases(self, aliases: dict) -> None:
        """Register reply-button command aliases"""

        for label, command in aliases.items():
            if not command.startswith("/"):
                command = f"/{command}"

            self._button_aliases[label.lower()] = command

    def register_callback_handler(self, handler) -> None:
        """Register the inline callback handler"""
        self._callback_handler = handler

    def register_text_listener(self, handler) -> None:
        """Register the ordinary text listener"""
        self._text_listener = handler

    def register_photo_handler(self, handler) -> None:
        """Register the photo listener"""
        self._photo_handler = handler

    async def delete_message(self, *, message_id: int) -> None:
        """Remove a message from the authorized chat when Telegram permits it"""
        bot, chat_id = self._bot, self._chat_id

        if bot is None or chat_id is None:
            return

        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramAPIError as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.input.delete_failed",
                message="Could not delete the Telegram message", values={"error_type": type(error).__name__},
            )

    async def set_bot_commands(self, commands: list) -> None:
        """Publish command descriptions through Telegram"""

        if not self._running or self._bot is None:
            return

        try:
            await self._bot.set_my_commands(
                [BotCommand(command=c.lstrip("/"), description=d) for c, d in commands]
            )
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.bot_commands.update_failed",
                message=f"Telegram command menu update failed: {error}",
                values={"exception": error},
            )

    def set_bot_commands_sync(self, commands: list) -> None:
        """Schedule command publication from synchronous code"""

        if not self._running or self._loop is None:
            return

        try:
            asyncio.run_coroutine_threadsafe(
                coro=self.set_bot_commands(commands=commands),
                loop=self._loop,
            )
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.bot_commands.schedule_failed",
                message=f"Telegram command menu scheduling failed: {error}",
                values={"exception": error},
            )

    async def answer_callback(
        self, callback_query, text: str = "", show_alert: bool = False
    ) -> None:
        """Answer one inline callback query"""
        try:
            await asyncio.wait_for(fut=callback_query.answer(text=text or None, show_alert=show_alert), timeout=2.0)
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.callback.answer_failed",
                message=f"Telegram callback answer failed: {error}",
                values={"exception": error},
            )

    async def _resolve_approval(self, data: str, cb) -> None:
        """Resolve an approval callback and its waiting future"""
        verb, _, approval_id = data.partition(":")
        allowed = verb == "approve"
        entry = self._pending_approvals.pop(approval_id, None)

        if allowed:
            answer = "✅ allowed"
        else:
            answer = "✗ denied"

        if entry is None:
            await self.answer_callback(callback_query=cb)
            return

        future, message_id = entry

        if not future.done():
            future.set_result(allowed)

        await self.answer_callback(callback_query=cb, text=answer)

        if message_id is not None:
            try:
                if allowed:
                    mark = "✅ <b>Allowed</b>"
                else:
                    mark = "✗ <b>Denied</b>"
                await cast(Bot, self._bot).edit_message_reply_markup(
                    chat_id=self._chat_id,
                    message_id=message_id,
                    reply_markup=None,
                )
                await cast(Bot, self._bot).edit_message_text(
                    chat_id=self._chat_id,
                    message_id=message_id,
                    text=mark,
                    disable_web_page_preview=True,
                )
            except Exception as error:
                self.diagnostics.record(
                    level="debug",
                    event_name="telegram.approval.update_failed",
                    message=f"Telegram approval message update failed: {error}",
                    values={"exception": error},
                )

    async def _send_approval_message(self, text: str, approval_id: str) -> int | None:
        """Send an approval request with inline controls"""
        markup = build_inline_keyboard(rows=[[("✅ Allow", f"approve:{approval_id}"), ("❌ Deny", f"deny:{approval_id}")]])

        return await self._bot_send(text=text, reply_markup=markup)

    async def request_approval(self, text: str, timeout: float = 300.0) -> bool | None:
        """Wait asynchronously for a Telegram approval decision"""
        if not self._running or self._bot is None:
            return None

        approval_id = secrets.token_hex(nbytes=8)
        future = asyncio.get_running_loop().create_future()
        self._pending_approvals[approval_id] = (future, None)

        try:
            message_id = await asyncio.wait_for(
                fut=self._send_approval_message(text=text, approval_id=approval_id), timeout=10.0,
            )

            if message_id is None:
                return None

            if approval_id in self._pending_approvals:
                self._pending_approvals[approval_id] = (future, message_id)

            return await asyncio.wait_for(fut=future, timeout=timeout)
        except asyncio.TimeoutError:
            self.diagnostics.record(
                level="info",
                event_name="telegram.approval.timed_out",
                message=f"Telegram approval timed out: id={approval_id}",
                values={"approval_id": approval_id},
            )
            return None
        finally:
            self._pending_approvals.pop(approval_id, None)

    async def _bot_send(self, text: str, reply_markup=None, *, pace_last_chunk: bool = True) -> int | None:
        """Send paced message chunks and return the last identifier"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return None

        last_id: int | None = None
        chat_id = self._chat_id

        try:
            chunks = split_html_for_telegram(text=text)

            for index, chunk in enumerate(chunks):
                markup = None

                if index == len(chunks) - 1:
                    markup = reply_markup

                retry_delays = iter((0.5, 1.0))

                while True:
                    try:
                        message = await bot.send_message(
                            chat_id=chat_id,
                            text=chunk,
                            disable_web_page_preview=True,
                            reply_markup=markup,
                        )
                        break
                    except TelegramRetryAfter as error:
                        self.diagnostics.record(
                            level="info",
                            event_name="telegram.send.rate_limited",
                            message="Telegram delivery postponed until the rate limit expires",
                            values={"retry_after": error.retry_after},
                        )
                        await asyncio.sleep(delay=error.retry_after)
                    except (TelegramNetworkError, TelegramServerError) as error:
                        delay = next(retry_delays, None)

                        if delay is None:
                            raise

                        self.diagnostics.record(
                            level="info",
                            event_name="telegram.send.retrying",
                            message="Retrying a Telegram message chunk after a temporary failure",
                            values={"exception": error},
                        )
                        await asyncio.sleep(delay=delay)

                last_id = message.message_id

                if pace_last_chunk or index < len(chunks) - 1:
                    await asyncio.sleep(delay=_SEND_INTERVAL)
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.send.direct_failed",
                message="Telegram message could not be fully delivered",
                values={"exception": error},
            )
            return None

        return last_id

    async def send_immediate(self, text: str, reply_markup=None) -> int | None:
        """Send a message outside the batching queue"""
        return await self._bot_send(text=text, reply_markup=reply_markup, pace_last_chunk=False)

    async def schedule_queue_notice(self, *, message_id: int) -> None:
        """Send the queue notice without holding up submission intake"""
        task = asyncio.create_task(coro=self.show_queued_message(message_id=message_id))
        self._queue_notice_tasks.add(task)
        task.add_done_callback(self._queue_notice_tasks.discard)

    async def show_queued_message(self, *, message_id: int) -> None:
        """Reply to a waiting input with an inline cancellation control"""

        bot = self._bot
        pending = self.is_message_pending

        if bot is None or pending is None or not pending(message_id=message_id):
            return

        try:
            notice = await asyncio.wait_for(
                fut=bot.send_message(
                    chat_id=self._chat_id,
                    text=self.localization.t(key="tgm.message_queued"),
                    reply_parameters=ReplyParameters(message_id=message_id),
                    reply_markup=build_inline_keyboard(rows=[[(self.localization.t(key="tgm.queue_cancel"), f"queue:cancel:{message_id}")]]),
                ),
                timeout=2.0,
            )
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.queue.notice_failed",
                message="Could not show the Telegram queue control",
                values={"exception": error, "message_id": message_id},
            )
            return

        if self._bot is bot:
            self._queue_notices[message_id] = notice.message_id

            if not pending(message_id=message_id):
                await self.clear_queued_message(message_id=message_id)

    async def clear_queued_message(self, *, message_id: int) -> None:
        """Remove the cancellation control when a queued input begins execution"""

        notice_id = self._queue_notices.pop(message_id, None)
        bot = self._bot

        if bot is None or notice_id is None:
            return

        try:
            await asyncio.wait_for(
                fut=bot.edit_message_reply_markup(chat_id=self._chat_id, message_id=notice_id, reply_markup=None),
                timeout=2.0,
            )
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.queue.clear_failed",
                message="Could not remove the Telegram queue control",
                values={"exception": error, "message_id": message_id},
            )

    async def cancel_queued_message(self, *, callback_query) -> None:
        """Cancel the exact waiting input represented by a live queue notice"""

        source_id = None

        for message_id, notice_id in self._queue_notices.items():
            if notice_id == callback_query.message.message_id and callback_query.data == f"queue:cancel:{message_id}":
                source_id = message_id
                break

        cancelled = False

        if source_id is not None:
            del self._queue_notices[source_id]

            if self.cancel_pending_message is not None:
                cancelled = self.cancel_pending_message(message_id=source_id)

        if not cancelled:
            await self.answer_callback(callback_query=callback_query, text=self.localization.t(key="tgm.message_not_pending"))
            return

        await self.answer_callback(callback_query=callback_query)
        await callback_query.message.edit_reply_markup(reply_markup=None)
        await self._bot.send_message(
            chat_id=self._chat_id,
            text=self.localization.t(key="tgm.message_cancelled"),
            reply_parameters=ReplyParameters(message_id=source_id),
        )

    async def _reply_to_shell(self, *, command: str, run_shell: Callable[[str], Awaitable[ToolResult]]) -> None:
        try:
            async with self._typing_action():
                result = await run_shell(command)
        except Exception as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.shell.failed",
                message="Не удалось выполнить команду оболочки из Telegram", values={"exception": error},
            )
            await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.turn_failed")))
            return

        invocation = fit_head(text=f"!{command}", budget=400, localization=self.localization)
        status = self.localization.t(key="tgm.exit_code", code=result.exit_code)
        text = f"<pre>{escape_html(value=invocation)}</pre>\n<b>{escape_html(value=status)}</b>"
        output = fit_head(text=result.output, localization=self.localization)

        if output:
            text += f"\n<pre>{escape_html(value=output)}</pre>"

        await self.send_immediate(text=text)

    async def _voice_text(self, *, message: Message, voice: Voice) -> str:
        """Download a voice note in memory and report why it cannot become text"""
        api_key = str(self.services.settings.get(key="groq_transcription_api_key", default="")).strip()

        if not api_key:
            await self.send_immediate(text=self.localization.t(key="tgm.voice_not_configured"))
            return ""

        bot = cast(Bot, self._bot)
        transcribe = cast(Callable[..., Awaitable[str]], self._transcribe_voice)

        try:
            async with self._typing_action(thread_id=message.message_thread_id):
                file = await bot.get_file(file_id=voice.file_id)

                if file.file_path is None:
                    raise ValueError("Telegram returned no path for the voice message")

                path = Path(file.file_path)

                if path.suffix.lower() in (".oga", ".opus"):
                    path = path.with_suffix(suffix=".ogg")

                with io.BytesIO() as buffer:
                    await bot.download_file(file_path=file.file_path, destination=buffer)
                    transcript = await transcribe(api_key=api_key, filename=path.name, audio=buffer.getvalue())
        except Exception as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.voice.transcription_failed",
                message="Telegram voice message could not be transcribed", values={"error_type": type(error).__name__},
            )
            await self.send_immediate(text=self.localization.t(key="tgm.voice_transcription_failed"))
            return ""

        if not transcript:
            await self.send_immediate(text=self.localization.t(key="tgm.voice_empty"))

        return transcript

    async def _download_document(self, *, document) -> IncomingDocument:
        """Download an uploaded file and run the shared reader off the event loop"""
        buffer = io.BytesIO()
        await cast(Bot, self._bot).download(file=document, destination=buffer)
        return await asyncio.to_thread(
            cast(Callable[..., IncomingDocument], self._read_document),
            filename=document.file_name, data=buffer.getvalue(),
        )

    async def download_photo(self, message) -> bytes:
        """Download the largest photo of one message into memory"""
        bot = self._bot

        if not self._running or bot is None or not message.photo:
            raise RuntimeError("Photo download requires an active bot and a photo")

        buffer = io.BytesIO()

        try:
            await bot.download(file=message.photo[-1], destination=buffer)
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.photo.download_failed",
                message=f"Telegram photo download failed: {error}",
                values={"exception": error},
            )
            raise

        return buffer.getvalue()

    async def edit_message_text_by_id(self, message_id: int, text: str, reply_markup=None) -> bool:
        """Replace one sent message"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return False

        chunk = split_html_for_telegram(text=text)[0]

        try:
            await bot.edit_message_text(
                chat_id=self._chat_id,
                message_id=message_id,
                text=chunk,
                disable_web_page_preview=True,
                reply_markup=reply_markup,
            )
            return True
        except Exception as error:
            if "not modified" in str(error).lower():
                return True

            self.diagnostics.record(
                level="debug",
                event_name="telegram.edit.failed",
                message=f"Telegram edit failed: {error}",
                values={"exception": error},
            )
            return False

    async def replace_message_text(self, message_id: int, text: str) -> None:
        """Replace one sent message and append overflow chunks as new messages"""
        chunks = split_html_for_telegram(text=text)

        if await self.edit_message_text_by_id(message_id=message_id, text=chunks[0]):
            remainder = chunks[1:]
        else:
            remainder = chunks

        for chunk in remainder:
            if await self.send_immediate(text=chunk) is None:
                break

    async def pin_message_by_id(self, message_id: int) -> bool:
        """Pin one sent message"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return False

        try:
            await asyncio.wait_for(
                fut=bot.pin_chat_message(chat_id=self._chat_id, message_id=message_id, disable_notification=True),
                timeout=2.0,
            )
            return True
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.pin.failed",
                message=f"Telegram pin failed: {error}",
                values={"exception": error},
            )
            return False

    async def unpin_message_by_id(self, message_id: int) -> None:
        """Unpin one sent message"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return

        try:
            await bot.unpin_chat_message(
                chat_id=self._chat_id,
                message_id=message_id,
            )
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.unpin.failed",
                message=f"Telegram unpin failed: {error}",
                values={"exception": error},
            )

    def _report_scheduled(self, future) -> None:
        """Report an exception raised by a scheduled coroutine"""
        try:
            error = future.exception(timeout=1.0)
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.coroutine.inspection_failed",
                message=f"Telegram scheduled coroutine inspection failed: {error}",
                values={"exception": error},
            )
            return

        if error is not None:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.coroutine.failed",
                message=f"Telegram scheduled coroutine failed: {error}",
                values={"exception": error},
            )

    def schedule_coro(self, coro) -> None:
        """Schedule bridge work from another thread"""
        if not self._running or self._loop is None:
            coro.close()
            return

        try:
            asyncio.run_coroutine_threadsafe(
                coro=coro,
                loop=self._loop,
            ).add_done_callback(fn=self._report_scheduled)
        except Exception as error:
            coro.close()
            self.diagnostics.record(
                level="debug",
                event_name="telegram.coroutine.schedule_failed",
                message=f"Telegram coroutine scheduling failed: {error}",
                values={"exception": error},
            )

    async def edit_inline_message(self, callback_query, text: str, reply_markup=None) -> None:
        """Replace the message associated with a callback"""
        chunk = split_html_for_telegram(text=text)[0]

        try:
            await callback_query.message.edit_text(
                text=chunk,
                disable_web_page_preview=True,
                reply_markup=reply_markup,
            )
        except Exception as error:
            self.diagnostics.record(
                level="debug",
                event_name="telegram.inline_edit.failed",
                message=f"Telegram inline edit failed: {error}",
                values={"exception": error},
            )

    async def _run_typing(self, *, bot: Bot, chat_id: int) -> None:
        """Refresh the typing action without competing with other bridge work"""
        loop = asyncio.get_running_loop()

        while not self._typing_cancelling and self._typing_active():
            remaining = self._typing_retry_at - loop.time()
            if remaining > 0:
                await asyncio.sleep(delay=remaining)
                continue

            thread_id = self._typing_scopes[next(reversed(self._typing_scopes))] if self._typing_scopes else None

            try:
                await bot.send_chat_action(chat_id=chat_id, action="typing", message_thread_id=thread_id)
            except TelegramRetryAfter as error:
                self._typing_retry_at = loop.time() + max(4, error.retry_after)
                continue
            except Exception as error:
                self.diagnostics.record(
                    level="debug",
                    event_name="telegram.typing.action_failed",
                    message=f"Не удалось отправить индикатор печати в Telegram: {error}",
                    values={"exception": error},
                )

            await asyncio.sleep(delay=4)

    def _typing_active(self) -> bool:
        return (
            self._running and not self._stopping and not self.is_silent_turn
            and (self._typing_requested or bool(self._typing_scopes))
        )

    def _sync_typing(self) -> None:
        """Create or cancel the sole typing task on the bridge loop"""
        bot, chat_id = self._bot, self._chat_id
        active = self._typing_active() and bot is not None and chat_id is not None
        task = self._typing_task

        if task is not None:
            if not active and not task.done() and not self._typing_cancelling:
                self._typing_cancelling = True
                task.cancel()
        elif active:
            self._typing_task = asyncio.create_task(coro=self._run_typing(bot=bot, chat_id=chat_id), name="tg-typing")
            self._typing_task.add_done_callback(self._typing_done)

    def _typing_done(self, task: asyncio.Task) -> None:
        self._typing_task = None
        self._typing_cancelling = False
        error = None if task.cancelled() else task.exception()

        if error is None:
            self._sync_typing()
        else:
            self.diagnostics.record(
                level="debug", event_name="telegram.typing.task_failed",
                message="Сбой фоновой задачи индикатора печати в Telegram", values={"exception": error},
            )

    @asynccontextmanager
    async def _typing_action(self, *, thread_id: int | None = None) -> AsyncIterator[None]:
        if self.is_silent_turn:
            yield
            return

        scope = object()

        def activate() -> None:
            if self._running and not self._stopping:
                self._typing_scopes[scope] = thread_id
                self._sync_typing()

        timer = asyncio.get_running_loop().call_later(1.0, activate)

        try:
            yield
        finally:
            timer.cancel()
            if scope in self._typing_scopes:
                del self._typing_scopes[scope]
                self._sync_typing()

    def _set_typing_requested(self, requested: bool) -> None:
        if self._loop is not asyncio.get_running_loop() or not self._running or self._stopping:
            return

        self._typing_requested = requested
        self._sync_typing()

    def _schedule_typing(self, *, requested: bool) -> None:
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._set_typing_requested, requested)
            except RuntimeError:
                pass

    def start_typing(self) -> None:
        """Request the typing indicator from any thread"""
        self._schedule_typing(requested=True)

    def stop_typing(self) -> None:
        """Release the turn's typing indicator from any thread"""
        self._schedule_typing(requested=False)

    async def test_send(self, token: str, chat_id: int, text: str) -> tuple[bool, str]:
        """Send a test message without starting polling"""
        bot = Bot(
            token=token,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                disable_web_page_preview=True,
            )
            return True, "ok"
        except Exception as error:
            return False, str(error)
        finally:
            try:
                await bot.session.close()
            except Exception as error:
                self.diagnostics.record(
                    level="debug",
                    event_name="telegram.test.session_close_failed",
                    message=f"Telegram test session close failed: {error}",
                    values={"exception": error},
                )
