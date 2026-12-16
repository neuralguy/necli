from __future__ import annotations

import asyncio
import html
import io
import json
import random
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from stat import S_ISREG
from typing import Literal, cast
from urllib.parse import urlsplit

from aiogram import Bot, Dispatcher, F, loggers
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramAPIError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import (
    BotCommand,
    BufferedInputFile,
    Document,
    FSInputFile,
    InputMediaDocument,
    InputMediaPhoto,
    InputRichMessage,
    InputRichMessageMedia,
    Message,
    MessageGenerationStopped,
    ReplyKeyboardRemove,
    ReplyParameters,
    Update,
    Voice,
)
from aiohttp import ClientSession

try:
    from chatgpt_md_converter.html_splitter import split_html_for_telegram
except ModuleNotFoundError as exc:
    if exc.name != "chatgpt_md_converter" and not (exc.name or "").startswith("chatgpt_md_converter."):
        raise
    split_html_for_telegram = None

from necli.application.frontend.dependencies import FrontendServices
from necli.application.sessions.session import Session
from necli.application.telegram_pool import TelegramPoolService
from necli.application.workspace_context import checked_path
from necli.core.models.agent import ModelSelection
from necli.core.models.events import BackgroundJobEvent
from necli.core.models.planning import Plan
from necli.core.models.telegram import IncomingAttachment, IncomingMessage
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.core.ports.background import BackgroundProcessControl
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.telegram_pool import TelegramLease
from necli.interfaces.shared.direct_input import direct_file
from necli.interfaces.shared.localization import Localization
from necli.interfaces.shared.session_export import build_export_markdown
from necli.interfaces.telegram.attachments import download_attachment, message_files
from necli.interfaces.telegram.background_views import BackgroundJobView
from necli.interfaces.telegram.constants import MESSAGE_LIMIT
from necli.interfaces.telegram.event_mirror import (
    format_assistant,
    format_plan,
    format_provider_status,
    format_reasoning,
    format_task_status,
    format_tool_heading,
    format_tool_parameters,
    format_tool_result,
    format_turn_failure,
    task_status_header,
    task_tool_entry,
)
from necli.interfaces.telegram.keyboards import build_inline_keyboard
from necli.interfaces.telegram.projection import TelegramProjection, TelegramSubagentRun
from necli.interfaces.telegram.rich_delivery import (
    RICH_REJECTED,
    Draft,
    FinalAnswer,
    ToolMessage,
    with_flood_wait,
)
from necli.interfaces.telegram.rich_format import (
    RICH_TEXT_LIMIT,
    Answer,
    rich_answer,
    telegram_json,
)
from necli.interfaces.telegram.rich_input import quote_context, rich_text
from necli.interfaces.telegram.session_history import (
    ArchivedTask,
    session_history,
    task_preview_path,
)
from necli.interfaces.telegram.subagent_views import SubagentView
from necli.interfaces.telegram.task_preview import TelegramTaskPreview
from necli.interfaces.telegram.topics import TelegramTopics
from necli.interfaces.telegram.view_helpers import escape_html, fit_head

_SEND_INTERVAL = 0.2


class _HttpProxySession(AiohttpSession):
    """Use aiohttp's native transport for HTTP and HTTPS proxies"""

    def __init__(self, *, proxy: str) -> None:
        """Keep the proxy URL until a client is needed"""
        super().__init__(json_loads=telegram_json)
        self._proxy_url = proxy
        self._client: ClientSession | None = None

    async def create_session(self) -> ClientSession:
        """Reuse a client with the configured proxy for requests and downloads"""

        if self._client is None or self._client.closed:
            self._client = ClientSession(proxy=self._proxy_url)

        return self._client

    async def close(self) -> None:
        """Close the HTTP client and let SSL connections finish shutting down"""

        if self._client is not None and not self._client.closed:
            await self._client.close()
            await asyncio.sleep(delay=0.25)


class TelegramBridge:
    """Own the Telegram bot, dispatcher, queues, and background tasks"""

    def __init__(
        self, *, services: FrontendServices, localization: Localization, diagnostics: DiagnosticSink,
        pool: TelegramPoolService | None = None,
        transcribe_voice: Callable[..., Awaitable[str]] | None = None,
        run_shell: Callable[[str], Awaitable[ToolResult]] | None = None,
        projection: TelegramProjection | None = None,
        processes: BackgroundProcessControl | None = None,
    ) -> None:
        """Initialize inactive transport state with injected dependencies"""
        self.services = services
        self.localization = localization
        self.diagnostics = diagnostics
        self.pool = pool
        self.topic_busy: Callable[[], bool] | None = None
        self.reset_active_topic: Callable[[], Awaitable[None]] | None = None
        self.topics: TelegramTopics | None = None
        self._transcribe_voice = transcribe_voice
        self._run_shell = run_shell
        self._projection = projection
        self._processes = processes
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
        self._silent_buffer: list[tuple[str, object | None] | tuple[str, object | None, int | None] | ToolMessage] = []
        self._silent_partial = ""
        self._buffered_answer: FinalAnswer | None = None
        self._draft: Draft | None = None
        self._draft_supported = True
        self._rich_supported = True
        self._draft_thread: int | None = None
        self._next_thread: int | None = None
        self._incoming_threads: dict[int, int] = {}
        self._media_ids: dict[tuple[Path, int, int, bool], str] = {}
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
        self._task_status_message_id: int | None = None
        self._task_previews: dict[int, TelegramTaskPreview] = {}
        self._task_preview_updates: dict[int, asyncio.Task] = {}
        self._task_preview_jobs: dict[str, tuple[TelegramTaskPreview, int]] = {}
        self._task_preview_runs: dict[str, tuple[TelegramTaskPreview, int]] = {}
        self._task_status_text = ""
        self._task_status_model: ModelSelection | None = None
        self._task_status_session: Session | None = None
        self._task_preview_paths: tuple[Path, Path] | None = None
        self._task_status_data = self._empty_task_status_data()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._command_handlers: dict = {}
        self._callback_handler = None
        self._button_aliases: dict[str, str] = {}
        self._text_listener = None
        self._document_handler: Callable[..., Awaitable[bool]] | None = None
        self._photo_handler = None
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

    def _configured_proxy(self) -> str:
        """Read the current global proxy for Telegram Bot API traffic"""
        return str(self.services.settings.get(key="proxy", default="")).strip()

    def _proxy_session(self, *, proxy: str) -> AiohttpSession | None:
        """Build the session for a proxy or use the default session for direct access"""
        scheme = urlsplit(url=proxy).scheme

        if scheme in {"http", "https"}:
            return _HttpProxySession(proxy=proxy)

        if scheme in {"socks", "socks5h"}:
            proxy = f"socks5:{proxy.partition(':')[2]}"

        if proxy:
            return AiohttpSession(proxy=proxy, json_loads=telegram_json)

        return None

    def _create_bot(self, *, token: str, proxy: str) -> Bot:
        """Build a bot for the selected route"""
        session = self._proxy_session(proxy=proxy)
        default = DefaultBotProperties(parse_mode=ParseMode.HTML)

        if session is None:
            bot = Bot(token=token, default=default)
            bot.session.json_loads = telegram_json
            return bot

        return Bot(token=token, session=session, default=default)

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
                    candidate = self._create_bot(token=lease.bot.token, proxy=self._configured_proxy())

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

        if split_html_for_telegram is None:
            error = RuntimeError("Telegram support requires chatgpt-md-converter")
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

            proxy = self._configured_proxy()

            try:
                self._bot = self._create_bot(token=token, proxy=proxy)
                me = await self._bot.get_me()

                if self._lease is not None and me.id != self._lease.bot.bot_id:
                    raise RuntimeError("Bot identity does not match its reservation")

                if self.topic_busy is not None and chat_id > 0 and self.pool is not None and me.has_topics_enabled:
                    self.topics = TelegramTopics(pool=self.pool, bot=self._bot, username=me.username, chat_id=chat_id, services=self.services)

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
                self.topics = None
                return False, f"connection error: {error}"

            self._chat_id = chat_id
            self._dp = Dispatcher()
            self._send_queue = asyncio.Queue()
            self.incoming_queue = asyncio.Queue(maxsize=1000)

            target_chat = self._chat_id
            bot = self._bot
            media_groups: dict[str, list[Message]] = {}

            async def accept_message(*, message: Message, text: str, continuation_ids: tuple[int, ...] = ()) -> None:
                """Route a complete submission to controls or to the agent queue"""
                if self.topics is not None:
                    self.topics.thread.set(message.message_thread_id or 0)

                attachments: tuple[IncomingAttachment, ...] = ()
                group_id = message.media_group_id
                document_handler = self._document_handler

                if document_handler is not None and group_id is None and message.document is not None and message.animation is None:
                    if await document_handler(document=message.document):
                        return

                files = message_files(message=message)

                if files and group_id is not None:
                    if group_id in media_groups:
                        media_groups[group_id].append(message)
                        return

                    source_messages = [message]
                    media_groups[group_id] = source_messages

                    try:
                        await asyncio.sleep(delay=0.4)
                    finally:
                        del media_groups[group_id]

                    source_messages.sort(key=lambda item: item.message_id)
                    message = source_messages[0]
                    captions = (item.caption.strip() for item in source_messages if item.caption)
                    text = "\n".join(filter(None, captions))
                    files = [entry for item in source_messages for entry in message_files(message=item)]

                if files:
                    try:
                        sessions = self.services.sessions
                        preview = text or files[0][2] or files[0][0]

                        if self.topics is not None:
                            async with self.topics.lock:
                                session = self.topics.prepare(thread=self.topics.thread.get(), preview=preview, upload=True)
                        else:
                            session = self.services.runtime.session

                            if not session.message_count:
                                sessions.rename(session=session, user_text=preview)

                        directory = (sessions.location(session=session, create=True) / "attachments").resolve()
                        async with self._attachment_download_notice():
                            results = await asyncio.gather(*(
                                download_attachment(bot=bot, directory=directory, kind=kind, file_id=file_id, filename=name)
                                for kind, file_id, name in files
                            ), return_exceptions=True)

                        attachments = tuple(result for result in results if isinstance(result, IncomingAttachment))

                        if len(attachments) != len(results):
                            raise next(result for result in results if isinstance(result, BaseException))

                        if group_id is None and message.photo and self._photo_handler is not None:
                            if await self._photo_handler(path=attachments[0].path):
                                await self.delete_message(message_id=message.message_id)
                                return
                    except Exception as error:
                        self.diagnostics.record(
                            level="warning", event_name="telegram.attachment.intake_failed",
                            message="Не удалось принять вложение из Telegram", values={"exception": error},
                        )
                        await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.attachment_download_failed")))
                        return

                if message.voice is not None:
                    transcript = await self._voice_text(message=message, voice=message.voice, bot=bot)

                    if not transcript:
                        return

                    text = "\n\n".join(filter(None, (text, transcript)))

                    if text.startswith("/"):
                        text = f"{self.localization.t(key='tgm.voice_transcript')}: {text}"

                if not text and not attachments:
                    return

                accepts_controls = (
                    not attachments and message.voice is None and message.rich_message is None
                    and message.forward_origin is None and message.via_bot is None and message.quote is None
                )

                if accepts_controls:
                    alias = self._button_aliases.get(text.lower())

                    if alias is not None:
                        if self.topics is not None:
                            await self.remove_reply_keyboard()
                            return

                        text = alias

                listener = self._text_listener

                if listener is not None and accepts_controls:
                    try:
                        if await listener(text=text, message_ids=(message.message_id, *continuation_ids)):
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
                    run_shell is not None and accepts_controls and text.startswith("!") and message.text is not None
                    and message.from_user is not None and not message.from_user.is_bot
                ):
                    command = message.text.lstrip()[1:]
                    if self._stopping or not command.strip():
                        return

                    if message.chat.type != "private":
                        await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.shell_private_only")))
                    elif continuation_ids:
                        await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.shell_single_message")))
                    else:
                        task = asyncio.create_task(
                            coro=self._reply_to_direct_input(command=command, run_shell=run_shell),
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

                    if await self._dispatch_command(command=command, argument=argument, message=message):
                        return

                if message.from_user is None:
                    user_id = 0
                    username = ""
                else:
                    user_id = message.from_user.id
                    username = message.from_user.username or ""

                if message.message_thread_id is not None:
                    self._incoming_threads[message.message_id] = message.message_thread_id

                await cast(asyncio.Queue, self.incoming_queue).put(
                    IncomingMessage(
                        text=text,
                        chat_id=message.chat.id,
                        user_id=user_id,
                        username=username,
                        message_id=message.message_id,
                        attachments=attachments,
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

                if len(messages) > 1 and len(text) > MESSAGE_LIMIT:
                    await accept_message(
                        message=first, text=text, continuation_ids=tuple(part.message_id for part in messages[1:]),
                    )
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
                if self.topics is not None and message.message_thread_id is not None:
                    thread = message.message_thread_id
                    created = message.forum_topic_created

                    if created is not None:
                        async with self.topics.lock:
                            self.topics.prepare(thread=thread, preview="", automatic=bool(created.is_name_implicit))

                        return

                    if message.forum_topic_edited is not None and message.forum_topic_edited.name:
                        async with self.topics.lock:
                            binding = self.topics.bindings().get(thread)

                            if binding is not None and binding[1]:
                                self.topics.bind(thread=thread, session_id=binding[0])

                        return

                text = (message.text or message.caption or "").strip()

                if message.rich_message is not None:
                    text = rich_text(message=message.rich_message)

                quote = message.quote

                if quote is not None:
                    quoted = quote_context(text=quote)

                    if quoted:
                        text = f"{text}\n\n{quoted}".strip()

                plain_text = (
                    message.text is not None and message.quote is None and message.forward_origin is None
                    and message.via_bot is None and bool(text) and not text.startswith("/")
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

            self._dp.stopped_message_generation.register(self._stop_draft, F.chat.id == target_chat)

            @self._dp.callback_query(F.message.chat.id == target_chat)
            async def _on_cb(cb):  # type: ignore[no-redef]
                """Handle one accepted Telegram callback"""
                data = cb.data or ""

                if self.topics is not None:
                    if not isinstance(cb.message, Message):
                        await self.answer_callback(callback_query=cb, text=self.localization.t(key="tgm.stale_menu"), show_alert=True)
                        return

                    self.topics.thread.set(cb.message.message_thread_id or 0)

                    if data.startswith("cmd:"):
                        command = data.removeprefix("cmd:")

                        if command not in self._command_handlers:
                            await self.answer_callback(callback_query=cb, text=self.localization.t(key="tgm.stale_menu"), show_alert=True)
                            return

                        await self.answer_callback(callback_query=cb)

                        if self._text_listener is not None:
                            await self._text_listener(text=command, message_ids=())

                        await self._dispatch_command(command=command, argument="", message=None)
                        return

                    if data.startswith(("compress:", "stop:", "status:", "approve:", "deny:", "poll:")) and not self.in_active_topic():
                        await self.answer_callback(callback_query=cb, text=self.localization.t(key="tgm.topic_inactive"), show_alert=True)
                        return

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
                            callback_query=cb, text=self.localization.t(key="common.error"),
                            show_alert=True,
                        )
                else:
                    await cb.answer()

            self._running = True
            self._loop = asyncio.get_running_loop()
            self._polling_task = asyncio.create_task(
                coro=self._run_polling(proxy=proxy),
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

    async def _watch_proxy(self, *, bot: Bot, proxy: str) -> None:
        """Reconnect the Bot API transport while preserving polling and chat state"""
        while True:
            await asyncio.sleep(delay=1)
            configured = self._configured_proxy()

            if configured == proxy:
                continue

            proxy = configured

            try:
                session = self._proxy_session(proxy=proxy)

                if session is None:
                    session = AiohttpSession(json_loads=telegram_json)
            except (ValueError, RuntimeError):
                self.diagnostics.record(
                    level="warning", event_name="telegram.proxy.invalid",
                    message="Telegram proxy is invalid. The existing connection was kept", values={},
                )
                continue

            previous = bot.session
            session.api = previous.api
            bot.session = session
            await previous.close()
            self.diagnostics.record(
                level="info", event_name="telegram.proxy.changed",
                message="Telegram connection switched to the configured proxy route", values={},
            )

    async def _run_polling(self, *, proxy: str) -> None:
        """Run aiogram polling and monitor proxy changes until disconnect"""
        if self._stopping:
            return

        bot = cast(Bot, self._bot)
        watcher = asyncio.create_task(coro=self._watch_proxy(bot=bot, proxy=proxy), name="tg-proxy")

        try:
            loggers.dispatcher.disabled = True
            await cast(Dispatcher, self._dp).start_polling(
                bot,
                handle_signals=False,
                close_bot_session=False,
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
            watcher.cancel()

            try:
                await watcher
            except asyncio.CancelledError:
                pass
            except Exception as error:
                self.diagnostics.record(
                    level="warning", event_name="telegram.proxy.watch_failed",
                    message="Telegram proxy monitoring failed", values={"exception": error},
                )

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
                if isinstance(item, Draft):
                    await self._deliver_draft(draft=item)
                elif isinstance(item, FinalAnswer):
                    await self._send_final(answer=item)
                elif isinstance(item, ToolMessage):
                    await self._send_tool_message(tool=item)
                elif isinstance(item, ArchivedTask):
                    await self._send_archived_task(task=item)
                elif isinstance(item, dict):
                    await self._deliver_stream(item=item)
                else:
                    text, reply_markup, *destination = item
                    await self._bot_send(text=text, reply_markup=reply_markup, thread_id=next(iter(destination), None))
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
        return self.agent_busy and self._silent_mode

    @property
    def _silent_mode(self) -> bool:
        """Report the configured delivery mode outside a running turn as well"""
        return bool(self.services.settings.get(key="telegram_silent_mode", default=False))

    @property
    def silent_tool_dump(self) -> bool:
        """Report whether silent delivery includes individual tool results"""
        return bool(self.services.settings.get(key="telegram_silent_tool_dump", default=True))

    @property
    def _answer_only(self) -> bool:
        """Report whether tool results stay in the task card"""
        return self._silent_mode and not self.silent_tool_dump

    def set_silent_tool_dump(self, enabled: bool) -> None:
        """Persist the tool delivery choice and clear output hidden by the new setting"""
        if enabled and self.agent_busy and self._answer_only:
            self.discard_stream()

        self.services.settings.set_value(key="telegram_silent_tool_dump", value=enabled)

        if not enabled:
            self._silent_buffer.clear()

    @property
    def rich_messages(self) -> bool:
        """Report whether the chat uses structured Telegram output"""
        return self._rich_supported

    def in_active_topic(self, *, message_id: int | None = None) -> bool:
        """Keep controls and background continuations bound to their owning session"""
        if self.topics is None:
            return True

        thread = self.topics.thread.get()

        if message_id is not None:
            thread = self._incoming_threads.get(message_id, 0)

        return self.topics.find(session_id=self.services.runtime.session.id) == thread

    def reply_thread(self) -> int | None:
        """Resolve the task-local destination before asynchronous delivery"""
        if self.topics is not None:
            return self.topics.thread.get() or None

        return self._draft_thread

    async def begin_queued_message(self, *, message_id: int) -> None:
        """Remember where this turn originated and remove its queue control"""
        self._next_thread = self._incoming_threads.pop(message_id, None)

        if self.topics is not None:
            self.topics.thread.set(self._next_thread or 0)

        await self.clear_queued_message(message_id=message_id)

    def begin_turn(self) -> None:
        """Mark the start of a turn that may buffer outbound messages"""
        self.discard_draft()
        self._silent_partial = ""
        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None:
            preview.clear_stream_status()

        if self.topics is not None:
            thread = self.topics.find(session_id=self.services.runtime.session.id)
            self.topics.thread.set(thread or 0)
            self._draft_thread = thread or None
        else:
            self._draft_thread = self._next_thread

        self._next_thread = None
        self.turn_generation += 1
        self.agent_busy = True

    async def begin_terminal_turn(self, *, session: Session, preview: str) -> None:
        """Resolve the session's Telegram destination before mirroring a terminal prompt"""
        if self.topics is not None:
            title = (session.title or preview).strip() or self.localization.t(key="tgm.topic_new")

            try:
                await self.topics.ensure_thread(title=title, session_id=session.id)
            except (TelegramAPIError, ClientDecodeError) as error:
                self.diagnostics.record(
                    level="warning", event_name="telegram.topic.create_failed", message="Не удалось создать тему",
                    values={"session_id": session.id, "exception": error},
                )

        self.begin_turn()

    def _task_provider_status(self, *, model: ModelSelection, refresh_usage: bool = False) -> str:
        """Render usage for the account serving the task's selected model"""
        providers = self.services.providers
        routed_provider_id = ""

        if self._projection is not None:
            routed_provider_id = self._projection.routed_provider(session=self._task_status_session, router_id=model.model_id)

        return format_provider_status(
            providers=providers, provider=providers.get_provider(provider_id=model.provider_id),
            model=model, localization=self.localization, routed_provider_id=routed_provider_id, refresh_usage=refresh_usage,
        )

    async def begin_user_task(self, *, text: str, session: Session, message_id: str, model: ModelSelection) -> None:
        """Start a task status message and associate its snapshot with the archived prompt"""
        await self.begin_task_status(text=task_status_header(text=text), model=model, session=session)
        directory = self.services.sessions.location(session=session)
        self._task_preview_paths = (
            task_preview_path(directory=directory, message_id=message_id),
            task_preview_path(directory=directory, message_id=message_id, rich=True),
        )

    async def begin_task_status(self, text: str, *, model: ModelSelection | None = None, session: Session | None = None) -> None:
        """Send and periodically refresh the active task status message"""
        await self._finish_task_preview()

        finished = [identifier for identifier, previous in self._task_previews.items() if not previous.running and previous.selection is None and not previous.showing_plan]

        for identifier in finished[:-20]:
            del self._task_previews[identifier]

        self._task_preview_paths = None
        self._task_status_text = text
        self._task_status_model = model
        self._task_status_session = session
        self._task_status_data = self._empty_task_status_data()

        if model is not None:
            status = self._task_provider_status(model=model, refresh_usage=True)

            if status:
                text = f"{text}\n{status}"

        message_id, rich = await self._send_formatted_message(text=text, thread_id=self._draft_thread)
        self._task_status_message_id = message_id

        if message_id is not None:
            preview = TelegramTaskPreview(
                message_id=message_id, localization=self.localization, edit=self._edit_task_card, rich=rich,
            )
            if session is not None:
                preview.session_id = session.id

            self._task_previews[preview.message_id] = preview
            preview.changed.set()
            await self.pin_message_by_id(message_id=preview.message_id)
            task = asyncio.create_task(coro=self._run_task_status_updates(preview=preview), name="tg-task-status")
            self._task_preview_updates[preview.message_id] = task
            task.add_done_callback(partial(self._task_preview_update_done, message_id=preview.message_id))

    def _rich_task_card(self, *, text: str, rows: list[list[tuple[str, str]]]) -> InputRichMessage:
        """Compose a structured card from escaped presentation text and trusted actions"""
        sections = []
        pending = []
        block = ""

        for line in text.splitlines():
            if not block and line.startswith(("<pre>", "<blockquote>")):
                if pending:
                    sections.append(f"<p>{'<br>'.join(pending)}</p>")
                    pending.clear()

                block = line.partition(">")[0][1:]

            if block:
                sections.append(f"{line}\n")

                if f"</{block}>" in line:
                    block = ""
            elif line:
                pending.append(line)
            elif pending:
                sections.append(f"<p>{'<br>'.join(pending)}</p>")
                pending.clear()

        if pending:
            sections.append(f"<p>{'<br>'.join(pending)}</p>")

        markup = "".join(sections)

        for row in rows:
            if not row:
                markup += "<p>\u00a0</p>"
                continue

            buttons = "".join(
                f'<tg-button type="callback_data" data="{html.escape(data)}">{escape_html(value=label)}</tg-button>'
                for label, data in row
            )
            markup += f'<tg-button-row align="left">{buttons}</tg-button-row>'

        return InputRichMessage(html=markup, skip_entity_detection=True)

    async def _send_formatted_message(
        self, *, text: str, rich_text: str | None = None, thread_id: int | None = None,
    ) -> tuple[int | None, bool]:
        """Send escaped presentation text as rich blocks or standard HTML"""
        if self.rich_messages and self._bot is not None and self._chat_id is not None:
            try:
                message = await self._send_rich_page(page=self._rich_task_card(text=rich_text or text, rows=[]), thread_id=thread_id)
            except RICH_REJECTED as error:
                if isinstance(error, TelegramNotFound):
                    self._rich_supported = False

                self.diagnostics.record(level="debug", event_name="telegram.formatted.rejected", message=str(error), values={})
            except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
                self.diagnostics.record(level="warning", event_name="telegram.formatted.unconfirmed", message=str(error), values={})
                return None, False
            else:
                return message.message_id, True

        return await self._bot_send(text=text, thread_id=thread_id, prefer_rich=False), False

    async def _edit_task_card(
        self, *, message_id: int, text: str, rows: list[list[tuple[str, str]]], rich: bool,
    ) -> bool:
        """Edit one card in place without moving actions to another message"""
        if not rich:
            markup = None

            if rows:
                markup = build_inline_keyboard(rows=rows)

            return await self.edit_message_text_by_id(message_id=message_id, text=text, reply_markup=markup, prefer_rich=False)

        if self._bot is None or self._chat_id is None:
            return False

        bot = self._bot
        card = self._rich_task_card(text=text, rows=rows)

        try:
            await with_flood_wait(operation=lambda: bot.edit_message_text(
                chat_id=self._chat_id, message_id=message_id, rich_message=card,
                parse_mode=None, link_preview_options=None,
            ))
        except (TelegramAPIError, ClientDecodeError) as error:
            if "not modified" in str(error).lower():
                return True

            self.diagnostics.record(level="debug", event_name="telegram.card.edit_failed", message=str(error), values={})
            return False

        return True

    def _empty_task_status_data(self) -> dict:
        """Return a fresh accumulator for the active task status message"""
        return {
            "requests": 0,
            "input_tokens": 0,
            "cache_tokens": 0,
            "output_tokens": 0,
            "history": [],
            "agent_messages": {},
            "notice": None,
            "failure": None,
            "retrying": False,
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

    def record_agent_message(self, *, text: str) -> None:
        """Place an intermediate assistant message after the latest tool result"""
        data = self._task_status_data
        data["agent_messages"].setdefault(len(data["history"]), []).append(text)
        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None:
            preview.has_log = preview.rich
            preview.showing_log = True
            preview.changed.set()

    def record_tool_result(
        self,
        call: ToolCall | None,
        result: ToolResult,
    ) -> None:
        """Append a finished tool call to the task status history"""
        self._task_status_data["history"].append(task_tool_entry(call=call, result=result, localization=self.localization))
        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None and preview.rich and not preview.has_log:
            preview.has_log = True
            preview.changed.set()

    def _task_status_summary(self, *, rich: bool = False) -> str:
        """Build the task summary for a rich card or a standard message"""
        data = self._task_status_data
        model = self._task_status_model
        status = ""

        if model is not None:
            status = self._task_provider_status(model=model)

        summary = format_task_status(
            header=self._task_status_text, requests=data["requests"], tool_count=len(data["history"]),
            input_tokens=data["input_tokens"], cache_tokens=data["cache_tokens"], output_tokens=data["output_tokens"],
            history=data["history"], agent_messages=data["agent_messages"],
            localization=self.localization, provider_status=status, rich=rich,
        )
        notice = data["failure"] or data["notice"]
        footer = ""

        if notice is not None:
            footer = escape_html(value=fit_head(text=notice, budget=500, localization=self.localization))
            footer = f"\n\n{footer}"

        if rich:
            return f"{summary}{footer}"

        summary = split_html_for_telegram(text=summary, max_length=MESSAGE_LIMIT - len(footer))[0]
        return f"{summary.rstrip()}{footer}"

    @property
    def has_task_preview(self) -> bool:
        """Report whether task progress can be shown in the original chat message"""
        return self._task_status_message_id is not None

    def show_task_plan(self, *, plan: Plan) -> None:
        """Keep the active plan on its task card without suppressing standard-mode output"""
        preview = self._task_previews.get(self._task_status_message_id)

        if preview is None or not preview.rich:
            if plan.steps:
                self.send(text=format_plan(plan=plan, localization=self.localization))

            return

        preview.plan = ""

        if plan.steps:
            preview.plan = format_plan(plan=plan, localization=self.localization)
        else:
            preview.showing_plan = False

        preview.changed.set()

    def show_subagent_run(self, *, run_id: str, tracker: TelegramSubagentRun) -> None:
        """Attach a delegation to the current task in either delivery mode"""
        if self._task_status_message_id is not None:
            preview = self._task_previews[self._task_status_message_id]
            entry_id = preview.add(entry=SubagentView(localization=self.localization, tracker=tracker))
            self._task_preview_runs[run_id] = preview, entry_id

    def finish_subagent_run(self, *, run_id: str) -> None:
        """Finalize a delegation on its originating preview"""
        linked = self._task_preview_runs.pop(run_id, None)

        if linked is not None:
            preview, entry_id = linked
            preview.finish_entry(entry_id=entry_id)

    def show_background_job(self, *, event: BackgroundJobEvent) -> None:
        """Marshal process lifecycle events from worker threads to the chat loop"""
        loop = self._loop

        if loop is not None and self._running:
            loop.call_soon_threadsafe(self._update_task_preview_job, event, self._task_status_message_id)

    def _update_task_preview_job(self, event: BackgroundJobEvent, message_id: int | None) -> None:
        """Link running processes to their previews until they finish or detach"""
        if not self._running:
            return

        job = event.job

        if event.kind == "started":
            if message_id is None or self._processes is None:
                return

            preview = self._task_previews.get(message_id)

            if preview is not None:
                view = BackgroundJobView(localization=self.localization, processes=self._processes, snapshot=job)
                entry_id = preview.add(entry=view)
                self._task_preview_jobs[job.id] = preview, entry_id

            return

        linked = self._task_preview_jobs.pop(job.id, None)

        if linked is not None:
            preview, entry_id = linked

            if preview.selection == entry_id:
                cast(BackgroundJobView, preview.entries[entry_id]).finish(snapshot=job)

            preview.finish_entry(entry_id=entry_id)

    async def export_session(self, *, session_id: str | None = None) -> None:
        """Send the selected session's Markdown transcript to Telegram"""
        session = self.services.runtime.session

        if self.topics is not None and session_id is None:
            binding = self.topics.bindings().get(self.topics.thread.get())

            if binding is None:
                await self.send_immediate(text=self.localization.t(key="tgm.export_empty"))
                return

            session_id = binding[0]

        if session_id is not None and (session is None or session.id != session_id):
            session = self.services.sessions.load(session_id=session_id)

        if session is None or session.message_count == 0:
            await self.send_immediate(text=self.localization.t(key="tgm.export_empty"))
            return

        markdown = build_export_markdown(session=session, language=self.localization.get_lang())
        await self.send_document(content=markdown.encode(encoding="utf-8"), filename=f"{session.id}.md")

    async def navigate_task_preview(self, *, data: str, callback_query) -> None:
        """Acknowledge navigation and edit the preview that owns the keyboard"""
        message = callback_query.message
        preview = None

        if self._chat_id is not None and message is not None and message.chat.id == self._chat_id and callback_query.from_user.id == self._chat_id:
            preview = self._task_previews.get(message.message_id)

        if data == "taskv:export" and preview is not None and preview.session_id is not None:
            await self.answer_callback(callback_query=callback_query)
            await self.export_session(session_id=preview.session_id)
            return

        if data.startswith("taskv:stop:"):
            if (preview is None or preview.message_id != self._task_status_message_id or data != preview.stop_action
                    or not self.agent_busy):
                await self.answer_callback(callback_query=callback_query, text=self.localization.t(key="tgm.stale_menu"))
                return

            preview.stopped = True
            preview.stop_action = ""
            preview.changed.set()
            self.services.runtime.hard_stop()

            if self.cancel_active_turn is not None:
                self.cancel_active_turn()

            await self.answer_callback(callback_query=callback_query)
            return

        if preview is None or not preview.navigate(action=data.removeprefix("taskv:")):
            await self.answer_callback(callback_query=callback_query, text=self.localization.t(key="tgm.stale_menu"))
            return

        await self.answer_callback(callback_query=callback_query)
        await preview.refresh(live_summary=partial(self._task_status_summary, rich=preview.rich))

        if preview.closed and preview.message_id != self._task_status_message_id:
            self._task_previews.pop(preview.message_id, None)

    def _task_preview_update_done(self, task: asyncio.Task, *, message_id: int) -> None:
        """Release the updater and report refresh errors"""
        del self._task_preview_updates[message_id]

        if task.cancelled():
            return

        error = task.exception()

        if error is not None:
            self.diagnostics.record(
                level="debug", event_name="telegram.task_preview.refresh_failed", message=str(error),
                values={"message_id": message_id, "exception": error},
            )

    async def _run_task_status_updates(self, *, preview: TelegramTaskPreview) -> None:
        """Refresh live details, including processes that outlast the parent turn"""
        while preview.running or preview.changed.is_set():
            try:
                await asyncio.wait_for(fut=preview.changed.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass

            preview.changed.clear()
            await preview.refresh(live_summary=partial(self._task_status_summary, rich=preview.rich))

        if preview.closed and preview.message_id != self._task_status_message_id:
            self._task_previews.pop(preview.message_id, None)

    async def _finish_task_preview(self) -> None:
        """Freeze the task summary without closing its linked live details"""
        preview = self._task_previews.get(self._task_status_message_id)
        summaries = {}
        self.finish_request_notice()

        if self._task_preview_paths is not None:
            for rich, path in zip((False, True), self._task_preview_paths, strict=True):
                summaries[rich] = self._task_status_summary(rich=rich)

                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(data=summaries[rich], encoding="utf-8")
                except OSError as error:
                    self.diagnostics.record(level="warning", event_name="telegram.task_preview.save_failed", message="Could not save Telegram task preview", values={"exception": error})

        if preview is not None:
            live_summary = partial(self._task_status_summary, rich=preview.rich)
            preview.summary = summaries.get(preview.rich)

            if preview.summary is None:
                preview.summary = live_summary()

            preview.changed.set()
            updater = self._task_preview_updates.get(preview.message_id)

            if updater is not None and not preview.running:
                await asyncio.wait(fs=(updater,))
            else:
                await preview.refresh(live_summary=live_summary)

            if preview.closed:
                del self._task_previews[preview.message_id]

        self._task_preview_paths = None
        self._task_status_message_id = None

    async def end_turn(self, waiting: bool = False) -> None:
        """Freeze completed cards before sending the queued answer"""
        if waiting:
            self.show_action(action="waiting", can_stop=False)

            if self._buffered_answer is not None:
                await self._flush_silent_buffer()

            return

        preview = self._task_previews.get(self._task_status_message_id)

        if (self._draft is not None and self._draft.stopped) or (preview is not None and preview.stopped):
            self.finish_stream(text=None, final=True)

        if preview is not None:
            preview.clear_stream_status()

        self._silent_partial = ""
        await self._finish_task_preview()
        self._task_status_model = None
        self._task_status_session = None
        self._task_status_data = self._empty_task_status_data()
        self._streams.clear()
        self.discard_draft()
        self._draft_thread = None
        self.agent_busy = False
        await self._flush_silent_buffer()

    async def set_silent_mode(self, enabled: bool) -> None:
        """Persist silent mode and release buffered messages when disabling it"""
        self.services.settings.set_value(key="telegram_silent_mode", value=enabled)
        self.discard_stream()

        if not enabled:
            await self._flush_silent_buffer()

    async def _flush_silent_buffer(self) -> None:
        """Queue buffered tool results followed by the final answer"""
        answer, self._buffered_answer = self._buffered_answer, None
        queue = self._send_queue

        if queue is None:
            self._silent_buffer.clear()
            return

        pending = self._silent_buffer
        self._silent_buffer = []

        for item in pending:
            await queue.put(item)

        if answer is not None:
            await queue.put(item=answer)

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

            if self._silent_buffer or self._buffered_answer is not None:
                self.diagnostics.record(
                    level="warning",
                    event_name="telegram.silent_buffer.discarded",
                    message="Telegram silent output discarded during shutdown",
                    values={"count": len(self._silent_buffer) + int(self._buffered_answer is not None)},
                )

            self._running = False

            for task in (
                polling_task,
                self._sender_task,
                self._text_parts_task,
                *self._task_preview_updates.values(),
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
            self._task_previews.clear()
            self._task_preview_jobs.clear()
            self._task_preview_runs.clear()
            self._task_status_message_id = None
            self._task_status_model = None
            self._task_status_session = None
            self._task_preview_paths = None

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
            self.discard_draft()
            self._draft_supported = True
            self._rich_supported = True
            self._draft_thread = None
            self._next_thread = None
            self._incoming_threads.clear()
            self._media_ids.clear()
            self._silent_buffer = []
            self._silent_partial = ""
            self._buffered_answer = None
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
            self._document_handler = None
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
            self.topics = None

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

        item = (text, reply_markup)

        if self.topics is not None:
            item = (text, reply_markup, self.reply_thread())

        if self.is_silent_turn and not bypass_silent:
            if tool_result and self.silent_tool_dump:
                self._silent_buffer.append(item)

            return

        self._send_queue.put_nowait(item=item)

    def buffer_silent_answer(self, text: str, *, cancelled: bool) -> None:
        """Retain the final answer or the partial text of an interrupted stream"""
        answer = Answer.from_model(text=text, cancelled=cancelled)

        if answer is None or (answer.cancelled and not answer.text and self._buffered_answer is not None):
            return

        self.finish_stream(text=answer, final=True)

    def send_session_history(self, *, session: Session) -> None:
        """Queue recent tasks without opening or pinning a new live turn"""
        if not self._running or self._stopping or self._send_queue is None:
            return

        tasks = session_history(
            session=session, directory=self.services.sessions.location(session=session), localization=self.localization,
        )

        if not tasks:
            title = escape_html(value=session.title or session.id)
            self.send(text=self.localization.t(key="tgm.session_switched", title=title), bypass_silent=True)

        for task in tasks:
            self._send_queue.put_nowait(item=task)

    def send_tool_result(self, *, call: ToolCall, result: ToolResult) -> None:
        """Queue a live tool card according to the current delivery mode"""
        if not self._running or self._stopping or self._send_queue is None:
            return

        tool = ToolMessage(call=call, result=result, thread_id=self._draft_thread)

        if self.is_silent_turn:
            if self.silent_tool_dump:
                self._silent_buffer.append(tool)
        else:
            self._send_queue.put_nowait(item=tool)

    async def _send_tool_message(self, *, tool: ToolMessage) -> None:
        """Deliver a collapsible tool card and its complete JSON record"""
        call, result = tool.call, tool.result
        record = ToolExecutionRecord(call=call, result=result, round_index=0).to_dict()
        report = json.dumps({"call": record["call"], "result": record["result"]}, ensure_ascii=False, indent=2, default=str).encode()
        filename = f"{call.tool_name}.json"

        if self.rich_messages:
            heading = format_tool_heading(
                call=call, result=result, token_counter=self.services.runtime.session.token_counter, localization=self.localization,
            )
            markup = f"<p>{escape_html(value=heading)}</p>"
            sections = [("tgm.tool_parameters", format_tool_parameters(call=call)), ("tgm.tool_output", result.output)]
            document = '<tg-document src="tg://document?id=tool-record"></tg-document>'
            overhead = len(markup.encode()) + len(document)
            rendered = []

            for key, text in sections:
                label = escape_html(value=self.localization.t(key=key))
                opening = f"<details><summary>{label}</summary><pre>"
                closing = "</pre></details>"
                content = escape_html(value=text)
                overhead += len(opening.encode()) + len(closing)
                rendered.append((opening, content, closing))

            budget = max(0, RICH_TEXT_LIMIT - overhead)

            for index, (opening, content, closing) in enumerate(rendered):
                remaining = sum(len(part.encode()) for _, part, _ in rendered[index + 1:])
                available = max(budget - remaining, budget // (len(rendered) - index))
                limited = content.encode()[:max(0, available - len("…".encode()))].decode(errors="ignore")

                if len(content.encode()) > available:
                    prefix, separator, tail = limited.rpartition("&")

                    if separator and ";" not in tail:
                        limited = prefix

                    content = f"{limited}…"

                markup += f"{opening}{content}{closing}"
                budget -= len(content.encode())

            attachment = InputRichMessageMedia(id="tool-record", media=InputMediaDocument(media=BufferedInputFile(file=report, filename=filename)))

            try:
                await self._send_rich_page(page=InputRichMessage(html=f"{markup}{document}", media=[attachment], skip_entity_detection=True), thread_id=tool.thread_id)
                return
            except RICH_REJECTED as error:
                self.diagnostics.record(level="debug", event_name="telegram.rich.tool_rejected", message=str(error), values={})

        text = format_tool_result(call=call, result=result, settings=self.services.settings, localization=self.localization)
        message_id = await self._bot_send(text=text, thread_id=tool.thread_id, prefer_rich=False)

        if message_id is not None:
            await self.send_document(content=report, filename=filename, thread_id=tool.thread_id, reply_to=message_id)

    async def _send_archived_task(self, *, task: ArchivedTask) -> None:
        """Restore one card, optional tool messages and the complete answer in order"""
        answer_only = self._answer_only
        summary = split_html_for_telegram(text=task.standard_summary)[0]
        message_id, rich = await self._send_formatted_message(text=summary, rich_text=task.rich_summary)

        if message_id is not None:
            preview = TelegramTaskPreview(
                message_id=message_id, localization=self.localization, edit=self._edit_task_card, rich=rich, session_id=task.session_id,
            )
            if rich:
                preview.summary = task.rich_summary
            else:
                preview.summary = summary

            preview.has_log = rich and len(task.rich_summary.split("\n\n", 3)) > 2 and task.has_log
            self._task_previews[message_id] = preview
            await preview.refresh(live_summary=self._task_status_summary)

        if not answer_only:
            for call, result in task.tools:
                await self._send_tool_message(tool=ToolMessage(call=call, result=result))

        await self._send_final(answer=FinalAnswer(answer=task.answer))

    def show_action(self, *, action: str, can_stop: bool) -> None:
        """Keep a stable localized phrase until the active action changes"""
        preview = self._task_previews.get(self._task_status_message_id)
        status = ""

        if preview is not None and preview.action == action:
            status = html.unescape(preview.stream_status)
        else:
            icon = {"research": "🔎", "work": "🛠️", "testing": "🧪", "waiting": "⏳", "answer": "📝"}[action]
            phrase = self.localization.t(key=f"tgm.action_{action}_{random.randrange(10)}")
            status = f"{icon} {phrase}"

        if preview is not None:
            preview.action = action
            preview.stream_status = escape_html(value=status)
            preview.changed.set()

        if self.is_silent_turn:
            if not self.silent_tool_dump and preview is not None and not preview.stopped:
                if can_stop:
                    if not preview.stop_action:
                        preview.stop_action = f"taskv:stop:{secrets.token_hex(nbytes=8)}"
                else:
                    preview.stop_action = ""

                preview.changed.set()

            return

        if preview is None and self.rich_messages and self._draft_supported and self.services.settings.get(key="telegram_show_thinking", default=True):
            self._queue_draft(status=status, can_stop=can_stop)

    def discard_draft(self) -> None:
        """Prevent a queued frame from appearing after a request has ended"""
        draft, self._draft = self._draft, None

        if draft is not None and draft.refresh is not None:
            draft.refresh.cancel()

    def _refresh_draft(self, *, draft: Draft) -> None:
        """Refresh an active frame before Telegram expires it"""
        draft.refresh = None

        if self._draft is draft and not draft.stopped and not draft.pending and self._send_queue is not None:
            draft.last_render = None
            draft.pending = True
            self._send_queue.put_nowait(item=draft)

    def _queue_draft(self, *, text: str = "", status: str = "", can_stop: bool = True) -> None:
        """Keep one pending update for the latest snapshot of the active request"""
        if not self._running or self._stopping or self._send_queue is None or self.is_silent_turn:
            return

        if self._draft is None:
            self._draft = Draft(id=secrets.randbelow(2**31 - 1) + 1, generation=self.turn_generation)

        draft = self._draft

        if draft.stopped:
            return

        draft.text = text
        draft.status = status
        draft.can_stop = can_stop

        if not draft.pending:
            draft.pending = True
            self._send_queue.put_nowait(item=draft)

    async def _deliver_draft(self, *, draft: Draft) -> None:
        """Send the newest frame without blocking finals behind draft retries"""
        draft.pending = False

        if (draft is not self._draft or draft.stopped or not self.rich_messages or not self._draft_supported
                or self._stopping or self.is_silent_turn or self._bot is None or self._chat_id is None):
            return

        rendered = draft.render(), draft.can_stop

        if rendered == draft.last_render:
            return

        try:
            await self._bot.send_rich_message_draft(
                chat_id=self._chat_id, message_thread_id=self._draft_thread, draft_id=draft.id,
                rich_message=rendered[0], can_stop=rendered[1], keep_on_stop=rendered[1], request_timeout=5,
            )
        except RICH_REJECTED as error:
            if isinstance(error, TelegramNotFound) or "private" in str(error).lower() or "method" in str(error).lower():
                self._draft_supported = False

            self.diagnostics.record(level="debug", event_name="telegram.draft.rejected", message=str(error), values={})

            if self._draft_supported or not draft.text or self._draft is not draft:
                return

            self.discard_draft()
            self.stream_text(text=draft.text)
        except TelegramRetryAfter as error:
            if draft is self._draft and not draft.stopped:
                if draft.refresh is not None:
                    draft.refresh.cancel()

                draft.refresh = asyncio.get_running_loop().call_later(error.retry_after, partial(self._refresh_draft, draft=draft))
        except (TelegramNetworkError, TelegramServerError) as error:
            self.diagnostics.record(level="debug", event_name="telegram.draft.delayed", message=str(error), values={})
        else:
            draft.visible = True
            draft.last_render = rendered

            if draft is self._draft and not draft.stopped:
                if draft.refresh is not None:
                    draft.refresh.cancel()

                draft.refresh = asyncio.get_running_loop().call_later(20.0, partial(self._refresh_draft, draft=draft))

            self.stop_typing()
            await asyncio.sleep(delay=_SEND_INTERVAL)

    async def _stop_draft(self, event: MessageGenerationStopped) -> None:
        """Interrupt only the still-active generation associated with this draft"""
        draft = self._draft

        if (draft is None or draft.stopped or not draft.visible or not draft.can_stop or not self.agent_busy
                or draft.generation != self.turn_generation or event.chat.id != self._chat_id
                or event.chat.type != "private" or event.message_thread_id != self._draft_thread or event.draft_id != draft.id):
            return

        draft.stopped = True

        if draft.refresh is not None:
            draft.refresh.cancel()

        self.services.runtime.hard_stop()

        if self.cancel_active_turn is not None:
            self.cancel_active_turn()

    def send_answer(self, *, answer: Answer) -> None:
        """Queue one complete answer for the current thread"""
        if self._running and not self._stopping and self._send_queue is not None:
            self._send_queue.put_nowait(item=FinalAnswer(answer=answer, thread_id=self._draft_thread))

    async def _send_rich_page(self, *, page: InputRichMessage, thread_id: int | None = None, reply_markup=None, reply_parameters: ReplyParameters | None = None) -> Message:
        """Send one persistent page on the same connection as normal Telegram output"""
        bot = cast(Bot, self._bot)
        return await with_flood_wait(operation=lambda: bot.send_rich_message(
            chat_id=self._chat_id, rich_message=page, message_thread_id=thread_id,
            reply_markup=reply_markup, reply_parameters=reply_parameters,
        ))

    async def _send_standard_answer(self, *, final: FinalAnswer) -> None:
        """Send the answer as standard HTML messages"""
        text = format_assistant(text=final.answer.text, cancelled=final.answer.cancelled, settings=self.services.settings)

        if text:
            await self._bot_send(text=text, thread_id=final.thread_id, prefer_rich=False)

    async def _send_final(self, *, answer: FinalAnswer) -> None:
        """Deliver a complete reply without duplicating ambiguously delivered pages"""
        if not self.rich_messages:
            await self._send_standard_answer(final=answer)
            return

        source = answer.answer.text

        if answer.answer.cancelled:
            source = f"<p><i>{self.localization.t(key='tgm.rich_interrupted')}</i></p>\n\n{source}"

        if self.services.settings.get(key="telegram_assistant_header", default=False):
            source = f"<p><b>{self.localization.t(key='tgm.assistant')}</b></p>\n\n{source}"

        sent = 0
        pages, attachment = rich_answer(text=source)

        try:
            for page in pages:
                await self._send_rich_page(page=page, thread_id=answer.thread_id)
                sent += 1
        except RICH_REJECTED as error:
            self.diagnostics.record(level="debug", event_name="telegram.rich.rejected", message=str(error), values={})

            if isinstance(error, TelegramNotFound):
                self._rich_supported = False

            if not sent:
                await self._send_standard_answer(final=answer)
                return

            attachment = True
        except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
            self.diagnostics.record(level="warning", event_name="telegram.rich.unconfirmed", message=str(error), values={"confirmed_pages": sent})
            return

        if attachment:
            if not sent:
                excerpt = escape_html(value=answer.answer.text[:1200])
                await self._send_rich_page(page=InputRichMessage(html=f"<p>{excerpt}…</p>"), thread_id=answer.thread_id)

            await self.send_document(content=answer.answer.text.encode(), filename="answer.md", thread_id=answer.thread_id)

    def stream_text(self, text: str, *, kind: Literal["answer", "reasoning"] = "answer") -> None:
        """Coalesce model snapshots into one queued update per message"""
        if not text.strip() or not self._running or self._stopping or self._send_queue is None:
            return

        if self.is_silent_turn:
            if kind == "answer" and not self.silent_tool_dump:
                preview = self._task_previews.get(self._task_status_message_id)

                if preview is not None and not preview.stopped:
                    self._silent_partial = text

                    if not preview.stop_action:
                        preview.stop_action = f"taskv:stop:{secrets.token_hex(nbytes=8)}"
                        preview.changed.set()

            return

        if kind == "answer" and self.rich_messages and self._draft_supported:
            self._queue_draft(text=text)
            return

        if kind == "reasoning" and "answer" in self._streams and "reasoning" not in self._streams:
            return

        state = self._streams.setdefault(kind, {"text": "", "message_id": None, "pending": False, "thread": self._draft_thread})
        self._queue_preview(state=state, text=text, kind=kind)

    def _queue_preview(self, *, state: dict, text: str, kind: str) -> None:
        """Queue one update for the most recent snapshot of an editable message"""
        state["text"] = text

        if not state["pending"]:
            state["pending"] = True
            self._send_queue.put_nowait(item={"state": state, "final": False, "kind": kind})

    def show_request_retry(self, *, attempt: int, total: int) -> None:
        """Show the current model retry at the bottom of the task preview"""
        self.finish_request_notice(text=self.localization.t(key="tgm.model_retry", attempt=attempt, total=total))
        self._task_status_data["retrying"] = True

    def finish_request_notice(self, *, text: str | None = None, terminal: bool = False) -> None:
        """Update the temporary error or preserve a terminal one on the card"""
        data = self._task_status_data
        data["retrying"] = False

        if terminal:
            data["failure"] = text
        elif data["notice"] == text:
            return

        data["notice"] = None

        if not terminal:
            data["notice"] = text

        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None:
            preview.changed.set()

    def report_turn_failure(self, error: Exception) -> None:
        """Show the final reason without exposing the provider response or credentials"""
        self.finish_request_notice(text=format_turn_failure(
            error=error, localization=self.localization, model_request=self._task_status_data["retrying"],
        ), terminal=True)

    def report_queue_failure(self, error: Exception) -> None:
        """Report queue failures that occur outside task execution"""
        text = format_turn_failure(error=error, localization=self.localization, model_request=False)
        self.send(text=escape_html(value=text), bypass_silent=True)

    def discard_stream(self) -> None:
        """Clear live drafts and remove editable previews for an abandoned response"""
        self.discard_draft()
        self._silent_partial = ""
        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None:
            preview.clear_stream_status()

        for state in self._streams.values():
            state["text"] = ""

        self._finish_legacy(text=None, reasoning=None)

    def finish_stream(self, text: Answer | None, *, reasoning: str | None = None, final: bool = False) -> None:
        """Finalize streamed output at the destination selected by delivery mode"""
        draft = self._draft
        self.discard_draft()

        if draft is not None and draft.stopped:
            if text is None or not text.text:
                text = Answer(text=draft.text, cancelled=True)
            else:
                text = Answer(text=text.text, cancelled=True)

        preview = self._task_previews.get(self._task_status_message_id)

        if preview is not None:
            if preview.stopped or (text is not None and text.cancelled and not text.text):
                if text is not None and text.text:
                    text = Answer(text=text.text, cancelled=True)
                else:
                    text = Answer(text=self._silent_partial, cancelled=True)

            preview.clear_stream_status()

        self._silent_partial = ""

        if final and text is not None and (self.is_silent_turn or preview is not None):
            self._finish_legacy(text=None, reasoning=reasoning)
            self._buffered_answer = FinalAnswer(answer=text, thread_id=self._draft_thread)
            return

        if self.rich_messages:
            if self._streams:
                self._finish_legacy(text=None, reasoning=reasoning)
            elif reasoning is not None:
                self.send(text=reasoning)

            if text is not None:
                self.send_answer(answer=text)

            return

        legacy = None

        if text is not None:
            legacy = format_assistant(text=text.text, cancelled=text.cancelled, settings=self.services.settings)

        if not self._finish_legacy(text=legacy, reasoning=reasoning) and legacy is not None:
            self.send(text=legacy)

    def finish_reasoning(self, *, text: str) -> None:
        """Finalize a separate standard-message reasoning preview"""
        state = self._streams.pop("reasoning", None)

        if self._stopping or self._send_queue is None:
            return

        if state is None:
            self.send(text=text)
        else:
            self._send_queue.put_nowait(item={"state": state, "final": True, "text": text})

    def _finish_legacy(self, *, text: str | None, reasoning: str | None) -> bool:
        """Finalize conventional previews while retaining their existing telegram message IDs"""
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
                await self._bot_send(text=text, thread_id=state.get("thread"))

            return

        state["pending"] = False
        if item["kind"] == "reasoning":
            text = format_reasoning(text=state["text"], localization=self.localization)
        else:
            text = html.escape(s=state["text"], quote=False)

        chunk = split_html_for_telegram(text=text)[0]

        if state["message_id"] is None:
            state["message_id"] = await self._bot_send(text=chunk, thread_id=state.get("thread"))
        else:
            await self.edit_message_text_by_id(message_id=state["message_id"], text=chunk)
            await asyncio.sleep(delay=_SEND_INTERVAL)

    def can_send_files(self) -> bool:
        """Report whether the current bot can deliver files to its authorized chat"""
        return self._running and not self._stopping and self._bot is not None and self._chat_id is not None

    async def _send_rich_files(self, *, paths: list[Path], as_photo: bool, text: str) -> int | None:
        """Embed verified local attachments and reuse Telegram IDs for unchanged files"""
        markup = ""

        if text:
            pages, overflow = rich_answer(text=text)

            if len(pages) != 1 or overflow:
                return None

            markup = cast(str, pages[0].markdown)
        media = []
        keys = []

        for index, path in enumerate(paths):
            target = checked_path(path=path.resolve(strict=True))
            info = target.stat()

            if not S_ISREG(info.st_mode):
                raise ValueError(f"Not a regular file: {target}")

            key = target, info.st_mtime_ns, info.st_size, as_photo
            keys.append(key)
            file = self._media_ids.get(key) or FSInputFile(path=target)
            identifier = f"artifact-{index}"

            if as_photo:
                attachment = InputMediaPhoto(media=file)
                tag = f'<img src="tg://photo?id={identifier}">'
            else:
                attachment = InputMediaDocument(media=file)
                tag = f'<tg-document src="tg://document?id={identifier}"></tg-document>'

            caption = escape_html(value=path.name)
            markup = f"{markup}\n\n<figure>{tag}<figcaption>{caption}</figcaption></figure>"
            media.append(InputRichMessageMedia(id=identifier, media=attachment))

        if len(paths) == 1:
            label = escape_html(value=self.localization.t(key="tgm.copy_artifact_name"))
            name = html.escape(paths[0].name[:256])
            markup = f'{markup}\n\n<tg-button-row><tg-button type="copy_text" text="{name}">{label}</tg-button></tg-button-row>'

        page = InputRichMessage(markdown=markup, media=media, skip_entity_detection=True)

        try:
            message = await self._send_rich_page(page=page, thread_id=self.reply_thread())
        except RICH_REJECTED as error:
            if any(key in self._media_ids for key in keys):
                for key in keys:
                    self._media_ids.pop(key, None)

                return await self._send_rich_files(paths=paths, as_photo=as_photo, text=text)

            self.diagnostics.record(level="debug", event_name="telegram.rich.artifact_rejected", message=str(error), values={})
            return None

        if message.rich_message is not None:
            kind = "document"

            if as_photo:
                kind = "photo"

            blocks = [block for block in message.rich_message.blocks if block.type == kind]

            if len(blocks) >= len(keys):
                for key, block in zip(keys, blocks[-len(keys):], strict=True):
                    if block.type == "photo":
                        self._media_ids[key] = block.photo[-1].file_id
                    else:
                        self._media_ids[key] = block.document.file_id

            while len(self._media_ids) > 256:
                del self._media_ids[next(iter(self._media_ids))]

        return message.message_id

    async def send_files(self, *, paths: list[Path], as_photo: bool, rich_text: str = "") -> list[int]:
        """Upload a document, single photo or album to the authorized chat"""
        if not self.can_send_files():
            raise RuntimeError("Telegram bot is not connected")

        bot = cast(Bot, self._bot)
        chat_id = cast(int, self._chat_id)

        try:
            if self.rich_messages:
                message_id = await self._send_rich_files(paths=paths, as_photo=as_photo, text=rich_text)

                if message_id is not None:
                    return [message_id] * len(paths)

            if rich_text:
                await self._bot_send(text=cast(str, format_assistant(text=rich_text, cancelled=False, settings=self.services.settings)), thread_id=self.reply_thread())

            if as_photo and len(paths) > 1:
                messages = await bot.send_media_group(
                    chat_id=chat_id, message_thread_id=self.reply_thread(),
                    media=[InputMediaPhoto(media=FSInputFile(path=path)) for path in paths],
                )
            elif as_photo:
                messages = [await bot.send_photo(chat_id=chat_id, photo=FSInputFile(path=paths[0]), message_thread_id=self.reply_thread())]
            else:
                messages = [await bot.send_document(chat_id=chat_id, document=FSInputFile(path=paths[0]), message_thread_id=self.reply_thread())]
        except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
            raise RuntimeError("Telegram did not confirm delivery. Check the chat before retrying") from error
        except TelegramAPIError as error:
            raise RuntimeError(error.message) from error

        if len(messages) != len(paths):
            raise RuntimeError("Telegram returned an unexpected number of message IDs. Check the chat before retrying")

        return [message.message_id for message in messages]

    async def download_document(self, *, document: Document) -> bytes:
        """Download a Telegram document into memory without adding it to the session"""
        bot = cast(Bot, self._bot)
        file = await bot.get_file(file_id=document.file_id)

        if file.file_path is None:
            raise ValueError("Telegram did not provide a document download path")

        with io.BytesIO() as buffer:
            await bot.download_file(file_path=file.file_path, destination=buffer)
            return buffer.getvalue()

    async def send_document(self, *, content: bytes, filename: str, thread_id: int | None = None, reply_to: int | None = None) -> None:
        """Upload an in-memory document to the authorized chat"""
        bot = self._bot

        if bot is None or self._chat_id is None:
            raise RuntimeError("Telegram bot is not connected")

        if thread_id is None and self.topics is not None:
            thread_id = self.reply_thread()

        parameters = None

        if reply_to is not None:
            parameters = ReplyParameters(message_id=reply_to)

        document = BufferedInputFile(file=content, filename=filename)

        if self.rich_messages and reply_to is None:
            media = InputRichMessageMedia(id="document", media=InputMediaDocument(media=document))
            tag = '<tg-document src="tg://document?id=document"></tg-document>'

            try:
                await self._send_rich_page(page=InputRichMessage(html=tag, media=[media]), thread_id=thread_id, reply_parameters=parameters)
                return
            except RICH_REJECTED as error:
                self.diagnostics.record(level="debug", event_name="telegram.rich.document_rejected", message=str(error), values={})

        await with_flood_wait(operation=lambda: bot.send_document(
            chat_id=self._chat_id, message_thread_id=thread_id, reply_parameters=parameters, document=document,
        ))

    async def send_photo(self, *, image: bytes, caption: str = "", message_id: int | None = None) -> int | None:
        """Update an existing photo or send a new one and return its message identifier"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return None

        photo = BufferedInputFile(file=image, filename="screen.png")
        thread_id = None

        if self.topics is not None:
            thread_id = self.reply_thread()

        try:
            if self.rich_messages:
                photo_tag = '<img src="tg://photo?id=screenshot">'
                markup = f'<figure>{photo_tag}<figcaption>{escape_html(value=caption)}</figcaption></figure>'
                page = InputRichMessage(html=markup, media=[InputRichMessageMedia(id="screenshot", media=InputMediaPhoto(media=photo))])

                try:
                    if message_id is not None:
                        await bot.edit_message_text(chat_id=self._chat_id, message_id=message_id, rich_message=page, parse_mode=None, link_preview_options=None)
                        return message_id

                    message = await self._send_rich_page(page=page, thread_id=thread_id)
                    return message.message_id
                except RICH_REJECTED as error:
                    if "not modified" in error.message.lower():
                        return message_id

                    self.diagnostics.record(level="debug", event_name="telegram.rich.photo_rejected", message=str(error), values={})

            if message_id is not None:
                try:
                    await bot.edit_message_media(
                        chat_id=self._chat_id, message_id=message_id,
                        media=InputMediaPhoto(media=photo, caption=caption),
                    )
                    return message_id
                except TelegramBadRequest as error:
                    description = error.message.lower()

                    if "message is not modified" in description:
                        return message_id

                    if "message to edit not found" not in description and "message can't be edited" not in description:
                        raise

            message = await bot.send_photo(chat_id=self._chat_id, photo=photo, caption=caption or None, message_thread_id=thread_id)
            return message.message_id
        except Exception as error:
            self.diagnostics.record(
                level="warning",
                event_name="telegram.photo.send_failed",
                message=f"Telegram photo send failed: {error}",
                values={"exception": error},
            )
            return None

    async def _dispatch_command(self, *, command: str, argument: str, message: Message | None) -> bool:
        """Run a registered command in the source topic for messages and inline buttons"""
        handler = self._command_handlers.get(command)

        if handler is None:
            return False

        try:
            if self.topics is not None and command in ("/stop", "/status", "/plan", "/compress") and not self.in_active_topic():
                await self.send_immediate(text=self.localization.t(key="tgm.topic_inactive"))
            else:
                await handler(argument, message)
        except Exception as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.command.failed",
                message=f"Telegram command {command} failed: {error}", values={"command": command, "exception": error},
            )
            await self.send_immediate(text=f"❌ <i>cmd {escape_html(value=command)}: {escape_html(value=str(error))}</i>")

        return True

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

    def register_document_handler(self, *, handler: Callable[..., Awaitable[bool]]) -> None:
        """Register a handler that can consume a document before attachment routing"""
        self._document_handler = handler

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
            icon, key = "✅", "tgm.permission_allowed"
        else:
            icon, key = "✗", "tgm.permission_denied"

        label = self.localization.t(key=key)
        answer = f"{icon} {label}"

        if entry is None:
            await self.answer_callback(callback_query=cb)
            return

        future, message_id = entry

        if not future.done():
            future.set_result(allowed)

        await self.answer_callback(callback_query=cb, text=answer)

        if message_id is not None:
            try:
                mark = f"{icon} <b>{label}</b>"
                await cast(Bot, self._bot).edit_message_reply_markup(
                    chat_id=self._chat_id,
                    message_id=message_id,
                    reply_markup=None,
                )
                await self.edit_message_text_by_id(message_id=message_id, text=mark)
            except Exception as error:
                self.diagnostics.record(
                    level="debug",
                    event_name="telegram.approval.update_failed",
                    message=f"Telegram approval message update failed: {error}",
                    values={"exception": error},
                )

    async def _send_approval_message(self, text: str, approval_id: str) -> int | None:
        """Send an approval request with inline controls"""
        markup = build_inline_keyboard(rows=[[
            (self.localization.t(key="tgm.permission_allow"), f"approve:{approval_id}"),
            (self.localization.t(key="tgm.permission_deny"), f"deny:{approval_id}"),
        ]])

        return await self._bot_send(text=text, reply_markup=markup, thread_id=self._draft_thread)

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

    async def _bot_send(self, text: str, reply_markup=None, *, pace_last_chunk: bool = True, split: bool = True, thread_id: int | None = None, reply_parameters: ReplyParameters | None = None, prefer_rich: bool = True, retry: bool = True) -> int | None:
        """Send paced message chunks and return the last identifier"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return None

        if thread_id is None and self.topics is not None:
            thread_id = self.topics.thread.get()

        thread_id = thread_id or None
        last_id: int | None = None
        chat_id = self._chat_id

        if prefer_rich and self.rich_messages:
            chunks = [text]

            if split and len(text.encode()) > RICH_TEXT_LIMIT:
                chunks = split_html_for_telegram(text=text, max_length=RICH_TEXT_LIMIT // 4)

            try:
                for index, chunk in enumerate(chunks):
                    markup = None

                    if index == len(chunks) - 1:
                        markup = reply_markup

                    message = await self._send_rich_page(
                        page=self._rich_task_card(text=chunk, rows=[]), thread_id=thread_id,
                        reply_markup=markup, reply_parameters=reply_parameters,
                    )
                    last_id = message.message_id

                    if pace_last_chunk or index < len(chunks) - 1:
                        await asyncio.sleep(delay=_SEND_INTERVAL)
            except RICH_REJECTED as error:
                if isinstance(error, TelegramNotFound):
                    self._rich_supported = False

                self.diagnostics.record(level="debug", event_name="telegram.formatted.rejected", message=str(error), values={})

                if last_id is not None:
                    text = "\n".join(chunks[index:])
            except (TelegramNetworkError, TelegramServerError, ClientDecodeError) as error:
                self.diagnostics.record(level="warning", event_name="telegram.formatted.unconfirmed", message=str(error), values={})
                return None
            else:
                return last_id

        try:
            chunks = [text]

            if split:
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
                            message_thread_id=thread_id,
                            disable_web_page_preview=True,
                            reply_markup=markup,
                            reply_parameters=reply_parameters,
                        )
                        break
                    except TelegramRetryAfter as error:
                        if not retry:
                            raise

                        self.diagnostics.record(
                            level="info",
                            event_name="telegram.send.rate_limited",
                            message="Telegram delivery postponed until the rate limit expires",
                            values={"retry_after": error.retry_after},
                        )
                        await asyncio.sleep(delay=error.retry_after)
                    except (TelegramNetworkError, TelegramServerError) as error:
                        if not retry:
                            raise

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
            if not retry:
                raise

            self.diagnostics.record(
                level="warning",
                event_name="telegram.send.direct_failed",
                message="Telegram message could not be fully delivered",
                values={"exception": error},
            )
            return None

        return last_id

    async def send_immediate(self, text: str, reply_markup=None, *, split: bool = True) -> int | None:
        """Send outside the batching queue, optionally preserving a payload that already fits"""
        return await self._bot_send(text=text, reply_markup=reply_markup, pace_last_chunk=False, split=split)

    async def remove_reply_keyboard(self) -> None:
        """Clear the obsolete reply keyboard where it appears, outside any topic"""
        await self._bot_send(
            text=self.localization.t(key="tgm.topic_keyboard_removed"), reply_markup=ReplyKeyboardRemove(),
            thread_id=0, pace_last_chunk=False,
        )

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
            notice_id = await asyncio.wait_for(
                fut=self._bot_send(
                    text=self.localization.t(key="tgm.message_queued"),
                    thread_id=self._incoming_threads.get(message_id),
                    pace_last_chunk=False,
                    retry=False,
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

        if self._bot is bot and notice_id is not None:
            self._queue_notices[message_id] = notice_id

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

        self._incoming_threads.pop(source_id, None)
        await self.answer_callback(callback_query=callback_query)
        await callback_query.message.edit_reply_markup(reply_markup=None)
        await self._bot_send(
            text=self.localization.t(key="tgm.message_cancelled"), pace_last_chunk=False, thread_id=self.reply_thread(),
            reply_parameters=ReplyParameters(message_id=source_id),
        )

    async def _reply_to_direct_input(self, *, command: str, run_shell: Callable[[str], Awaitable[ToolResult]]) -> None:
        """Send a local file or deliver a direct shell result without truncation"""
        failure = "chat.direct_file_failed"

        try:
            async with self._typing_action():
                path = await asyncio.to_thread(direct_file, text=command, working_directory=self.services.runtime.working_directory)

                if path is not None:
                    await self.send_files(paths=[path], as_photo=False)
                    return

                failure = "tgm.turn_failed"
                result = await run_shell(command)
        except Exception as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.direct_input_failed",
                message="Не удалось обработать прямой ввод из Telegram", values={"exception": error},
            )
            await self.send_immediate(text=escape_html(value=self.localization.t(key=failure)))
            return

        invocation = fit_head(text=f"!{command}", budget=400, localization=self.localization)
        status = self.localization.t(key="tgm.exit_code", code=result.exit_code)
        header = f"<pre>{escape_html(value=invocation)}</pre>\n<b>{escape_html(value=status)}</b>"

        if not result.output:
            await self.send_immediate(text=header)
            return

        if len(result.output) < MESSAGE_LIMIT:
            text = f"{header}\n<pre>{escape_html(value=result.output)}</pre>"
            utf16_units = len(text.encode(encoding="utf-16-le")) // 2

            if utf16_units <= MESSAGE_LIMIT:
                await self.send_immediate(text=text)
                return

        if await self.send_immediate(text=header) is None:
            return

        try:
            await self.send_document(content=result.output.encode(encoding="utf-8"), filename="shell-output.txt")
        except (RuntimeError, TelegramAPIError) as error:
            self.diagnostics.record(
                level="warning", event_name="telegram.shell.output_failed",
                message="Could not deliver the shell output document", values={"exception": error},
            )
            await self.send_immediate(text=escape_html(value=self.localization.t(key="tgm.shell_output_failed")))

    async def edit_message_text_by_id(self, message_id: int, text: str, reply_markup=None, *, prefer_rich: bool = True) -> bool:
        """Replace one sent message"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return False

        if prefer_rich and self.rich_messages:
            try:
                await with_flood_wait(operation=lambda: bot.edit_message_text(
                    chat_id=self._chat_id, message_id=message_id,
                    rich_message=self._rich_task_card(text=text, rows=[]), reply_markup=reply_markup,
                    parse_mode=None, link_preview_options=None,
                ))
                return True
            except RICH_REJECTED as error:
                if "not modified" in str(error).lower():
                    return True

                self.diagnostics.record(level="debug", event_name="telegram.formatted.edit_rejected", message=str(error), values={})
            except (TelegramAPIError, ClientDecodeError) as error:
                self.diagnostics.record(level="debug", event_name="telegram.edit.failed", message=str(error), values={})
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
        chunks = [text]

        if not self.rich_messages or len(text.encode()) > RICH_TEXT_LIMIT:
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

    async def edit_inline_message(self, callback_query, text: str, reply_markup=None) -> None:
        """Replace the message associated with a callback"""
        if self.rich_messages:
            await self.edit_message_text_by_id(message_id=callback_query.message.message_id, text=text, reply_markup=reply_markup)
            return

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

            thread_id = self._draft_thread

            if self._typing_scopes:
                thread_id = self._typing_scopes[next(reversed(self._typing_scopes))]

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
    async def _attachment_download_notice(self) -> AsyncIterator[None]:
        """Show a temporary download status outside the silent output buffer"""
        message_id = await self.send_immediate(text=escape_html(value=self.localization.t(key="chat.attachment_downloading")))

        try:
            yield
        finally:
            if message_id is not None:
                await self.delete_message(message_id=message_id)

    async def _voice_text(self, *, message: Message, voice: Voice, bot: Bot) -> str:
        """Transcribe a Telegram voice note without adding a file attachment"""
        transcribe = self._transcribe_voice
        api_key = str(self.services.settings.get(key="groq_transcription_api_key", default="")).strip()

        if not api_key or transcribe is None:
            await self.send_immediate(text=self.localization.t(key="tgm.voice_not_configured"))
            return ""

        try:
            async with self._typing_action(thread_id=message.message_thread_id):
                with io.BytesIO() as buffer:
                    async with self._attachment_download_notice():
                        file = await bot.get_file(file_id=voice.file_id)

                        if file.file_path is None:
                            raise ValueError("Telegram returned no path for the voice message")

                        await bot.download_file(file_path=file.file_path, destination=buffer)

                    path = Path(file.file_path)

                    if path.suffix.lower() in (".oga", ".opus"):
                        path = path.with_suffix(suffix=".ogg")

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

    @asynccontextmanager
    async def _typing_action(self, *, thread_id: int | None = None) -> AsyncIterator[None]:
        if self.is_silent_turn:
            yield
            return

        scope = object()

        if thread_id is None and self.topics is not None:
            thread_id = self.reply_thread()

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

    async def recent_updates(self, *, token: str) -> list[Update]:
        """Fetch updates for chat discovery without starting polling"""
        bot = self._create_bot(token=token, proxy=self._configured_proxy())

        try:
            return await bot.get_updates(request_timeout=10)
        finally:
            await bot.session.close()

    async def test_send(self, token: str, chat_id: int, text: str) -> tuple[bool, str]:
        """Send a test message without starting polling"""
        try:
            bot = self._create_bot(token=token, proxy=self._configured_proxy())
        except Exception as error:
            return False, str(error)

        try:
            await bot.send_rich_message(chat_id=chat_id, rich_message=self._rich_task_card(text=text, rows=[]))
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
