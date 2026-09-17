"""Provide the aiogram transport and lifecycle for the Telegram frontend

Constants:
    _SEND_INTERVAL: Defines the delay in seconds between queued message chunks

Objects:
    _bridge: Stores the lazily created process-wide bridge

Classes:
    IncomingMessage: Carries one accepted Telegram message to the input queue
    TelegramBridge: Owns the Telegram bot, dispatcher, queues, and background tasks
        __init__: Initializes inactive transport state
        is_running: Reports whether the transport accepts work
        chat_id: Returns the configured Telegram chat identifier
        is_silent_turn: Reports whether the active turn is buffering outbound messages
        start: Connects the bot and starts polling and queued delivery
        _run_polling: Runs aiogram polling until cancellation or failure
        _run_sender: Delivers messages from the outbound queue
        begin_turn: Marks the start of a turn that may buffer outbound messages
        end_turn: Marks turn completion and releases buffered messages
        set_silent_mode: Persists silent mode and releases buffered messages when disabling it
        _flush_silent_buffer: Moves buffered messages to the delivery queue
        stop: Stops background work and releases transport resources
        send: Adds a message to the outbound queue
        register_command: Registers a slash-command handler
        register_button_aliases: Registers reply-button command aliases
        register_callback_handler: Registers the inline callback handler
        register_text_listener: Registers the ordinary text listener
        set_bot_commands: Publishes command descriptions through Telegram
        set_bot_commands_sync: Schedules command publication from synchronous code
        answer_callback: Answers one inline callback query
        _resolve_approval: Resolves an approval callback and its waiting future
        _send_approval_message: Sends an approval request with inline controls
        request_approval: Waits synchronously for a Telegram approval decision
        _bot_send: Sends message chunks immediately and returns the last identifier
        send_immediate: Sends a message outside the batching queue
        edit_message_text_by_id: Replaces one sent message
        pin_message_by_id: Pins one sent message
        unpin_message_by_id: Unpins one sent message
        schedule_coro: Schedules bridge work from another thread
        edit_inline_message: Replaces the message associated with a callback
        _run_typing: Refreshes the typing action while active
        start_typing: Starts the typing action task
        _spawn_typing: Creates the typing action task on the bridge loop
        stop_typing: Stops the typing action task
        test_send: Sends a test message without starting polling

Functions:
    _done_wrap: Reports failures from scheduled coroutines
    get_bridge: Returns the lazily created process-wide bridge
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import html
from dataclasses import dataclass
from typing import cast

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from chatgpt_md_converter.html_splitter import split_html_for_telegram

import config
from config.logger import logger

_SEND_INTERVAL = 0.2


@dataclass
class IncomingMessage:
    """Carry one accepted Telegram message to the input queue"""

    text: str
    chat_id: int
    user_id: int
    username: str


class TelegramBridge:
    """Own the Telegram bot, dispatcher, queues, and background tasks"""

    def __init__(self):
        """Initialize inactive transport state"""
        self._bot: Bot | None = None
        self._dp: Dispatcher | None = None
        self._polling_task: asyncio.Task | None = None
        self._sender_task: asyncio.Task | None = None
        self._send_queue: asyncio.Queue | None = None
        self._silent_buffer: list[tuple[str, object | None]] = []
        self._turn_active = False
        self.incoming_queue: asyncio.Queue | None = None
        self._chat_id: int | None = None
        self._running = False
        self._lock = asyncio.Lock()
        self._typing_task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._command_handlers: dict = {}
        self._callback_handler = None
        self._button_aliases: dict[str, str] = {}
        self._text_listener = None
        self.agent_busy: bool = False
        self._pending_approvals: dict = {}
        self._approval_seq: int = 0

    @property
    def is_running(self) -> bool:
        """Report whether the transport accepts work"""
        return self._running

    @property
    def chat_id(self) -> int | None:
        """Return the configured Telegram chat identifier"""
        return self._chat_id

    async def start(self, token: str, chat_id: int) -> tuple[bool, str]:
        """Connect the bot and start polling and queued delivery"""

        async with self._lock:
            if self._running:
                return True, "already running"

            try:
                self._bot = Bot(
                    token=token,
                    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
                )
                me = await self._bot.get_me()
                logger.info(f"Telegram bot connected: @{me.username} id={me.id}")
            except Exception as error:
                logger.opt(exception=True).warning(f"Telegram bot initialization failed: {error}")

                if self._bot is not None:
                    await self._bot.session.close()

                self._bot = None
                return False, f"connection error: {error}"

            self._chat_id = chat_id
            self._dp = Dispatcher()
            self._send_queue = asyncio.Queue(maxsize=1000)
            self.incoming_queue = asyncio.Queue(maxsize=1000)

            target_chat = self._chat_id

            @self._dp.message(F.chat.id == target_chat)
            async def _on_msg(message):  # type: ignore[no-redef]
                """Handle one accepted Telegram message"""
                text = (message.text or message.caption or "").strip()

                if not text:
                    return

                alias = self._button_aliases.get(text)

                if alias is not None:
                    text = alias

                listener = self._text_listener

                if listener is not None:
                    try:
                        if await listener(text):
                            return
                    except Exception:
                        logger.exception("Telegram text listener failed")

                if text.startswith("/"):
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
                            logger.opt(exception=True).warning(
                                f"Telegram command {command} failed: {error}"
                            )
                            self.send(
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
                    )
                )
                logger.info(f"Telegram input: {text[:80]}")

            @self._dp.callback_query(F.message.chat.id == target_chat)
            async def _on_cb(cb):  # type: ignore[no-redef]
                """Handle one accepted Telegram callback"""
                data = cb.data or ""

                if data.startswith(("approve:", "deny:")):
                    await self._resolve_approval(data=data, cb=cb)
                    return

                handler = self._callback_handler

                if handler is not None:
                    try:
                        await handler(data, cb)
                    except Exception as error:
                        logger.opt(exception=True).warning(
                            f"Telegram callback {data} failed: {error}"
                        )
                        await cb.answer(
                            text=f"Error: {error}",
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
            logger.opt(exception=True).warning(f"Telegram polling crashed: {error}")
            self._running = False

    async def _run_sender(self) -> None:
        """Deliver messages from the outbound queue"""
        try:
            while self._running:
                queue = self._send_queue

                if queue is None:
                    break

                item = await queue.get()

                if item is None:
                    break

                if not self._running or self._bot is None:
                    break

                if isinstance(item, tuple):
                    text, reply_markup = item
                else:
                    text = item
                    reply_markup = None

                chunks = split_html_for_telegram(text=text)

                for index, chunk in enumerate(chunks):
                    bot = self._bot

                    if not self._running or bot is None:
                        return

                    if index == len(chunks) - 1:
                        markup = reply_markup
                    else:
                        markup = None

                    try:
                        await bot.send_message(
                            chat_id=cast(int, self._chat_id),
                            text=chunk,
                            disable_web_page_preview=True,
                            reply_markup=markup,
                        )
                    except Exception as error:
                        logger.opt(exception=True).warning(f"Telegram send failed: {error}")
                    await asyncio.sleep(delay=_SEND_INTERVAL)
        except asyncio.CancelledError:
            raise

    @property
    def is_silent_turn(self) -> bool:
        """Report whether the active turn is buffering outbound messages"""
        return self._turn_active and config.get_telegram_silent_mode()

    def begin_turn(self) -> None:
        """Mark the start of a turn that may buffer outbound messages"""
        self._turn_active = True

    async def end_turn(self) -> None:
        """Mark turn completion and release buffered messages"""
        self._turn_active = False
        await self._flush_silent_buffer()

    async def set_silent_mode(self, enabled: bool) -> None:
        """Persist silent mode and release buffered messages when disabling it"""
        config.set_telegram_silent_mode(enabled=enabled)

        if not enabled:
            await self._flush_silent_buffer()

    async def _flush_silent_buffer(self) -> None:
        """Move buffered messages to the delivery queue"""
        queue = self._send_queue

        if queue is None:
            self._silent_buffer.clear()
            return

        pending = self._silent_buffer
        self._silent_buffer = []

        for item in pending:
            await queue.put(item)

    async def stop(self) -> None:
        """Stop background work and release transport resources"""
        async with self._lock:
            if not self._running and self._bot is None:
                return

            self._running = False

            try:
                if self._dp is not None:
                    await self._dp.stop_polling()
            except Exception:
                logger.opt(exception=True).debug("Telegram polling stop failed")

            for task in (self._polling_task, self._sender_task, self._typing_task):
                if task and not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
                    except Exception:
                        logger.opt(exception=True).debug("Telegram task stop failed")
            self._typing_task = None

            if self._bot is not None:
                try:
                    await self._bot.session.close()
                except Exception:
                    logger.opt(exception=True).debug("Telegram bot session close failed")
            self._polling_task = None
            self._sender_task = None
            self._bot = None
            self._dp = None
            self._send_queue = None
            self._silent_buffer = []
            self._turn_active = False
            self.incoming_queue = None
            self._command_handlers = {}
            self._callback_handler = None
            self._button_aliases = {}
            self._text_listener = None

            for _approval_id, (future, _message_id) in list(self._pending_approvals.items()):
                if not future.done():
                    try:
                        future.set_result(None)
                    except Exception:
                        logger.opt(exception=True).debug(
                            "Telegram pending approval cancellation failed"
                        )
            self._pending_approvals = {}
            self._loop = None
            logger.info("Telegram bridge stopped")

    def send(self, text: str, reply_markup=None) -> None:
        """Add a message to the outbound queue"""

        if not self._running or self._send_queue is None:
            return

        if not text or not text.strip():
            return

        if self.is_silent_turn:
            self._silent_buffer.append((text, reply_markup))
            return

        try:
            self._send_queue.put_nowait((text, reply_markup))
        except asyncio.QueueFull:
            logger.warning("Telegram send queue is full")

    def register_command(self, cmd: str, handler) -> None:
        """Register a slash-command handler"""

        if not cmd.startswith("/"):
            cmd = f"/{cmd}"

        self._command_handlers[cmd.lower()] = handler

    def register_button_aliases(self, aliases: dict) -> None:
        """Register reply-button command aliases"""

        for label, command in aliases.items():
            if command.startswith("/"):
                self._button_aliases[label] = command
            else:
                self._button_aliases[label] = f"/{command}"

    def register_callback_handler(self, handler) -> None:
        """Register the inline callback handler"""
        self._callback_handler = handler

    def register_text_listener(self, handler) -> None:
        """Register the ordinary text listener"""
        self._text_listener = handler

    async def set_bot_commands(self, commands: list) -> None:
        """Publish command descriptions through Telegram"""

        if not self._running or self._bot is None:
            return

        try:
            await self._bot.set_my_commands(
                [BotCommand(command=c.lstrip("/"), description=d) for c, d in commands]
            )
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram command menu update failed: {error}")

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
            logger.opt(exception=True).debug(f"Telegram command menu scheduling failed: {error}")

    async def answer_callback(
        self, callback_query, text: str = "", show_alert: bool = False
    ) -> None:
        """Answer one inline callback query"""
        try:
            await callback_query.answer(text=text or None, show_alert=show_alert)
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram callback answer failed: {error}")

    async def _resolve_approval(self, data: str, cb) -> None:
        """Resolve an approval callback and its waiting future"""
        verb, _, approval_id = data.partition(":")
        allowed = verb == "approve"
        entry = self._pending_approvals.pop(approval_id, None)

        if allowed:
            answer = "✅ allowed"
        else:
            answer = "✗ denied"

        try:
            await cb.answer(text=answer, show_alert=False)
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram approval answer failed: {error}")

        if entry is None:
            return

        future, message_id = entry

        if not future.done():
            future.set_result(allowed)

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
                logger.opt(exception=True).debug(
                    f"Telegram approval message update failed: {error}"
                )

    async def _send_approval_message(self, text: str, approval_id: str) -> int | None:
        """Send an approval request with inline controls"""
        markup = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✅ Allow", callback_data=f"approve:{approval_id}"),
                    InlineKeyboardButton(text="✗ Deny", callback_data=f"deny:{approval_id}"),
                ]
            ]
        )
        chunk = split_html_for_telegram(text=text)[0]

        try:
            message = await cast(Bot, self._bot).send_message(
                chat_id=cast(int, self._chat_id),
                text=chunk,
                disable_web_page_preview=True,
                reply_markup=markup,
            )
            return message.message_id
        except Exception as error:
            logger.opt(exception=True).warning(f"Telegram approval send failed: {error}")
            return None

    def request_approval(self, text: str, timeout: float = 300.0) -> bool | None:
        """Wait synchronously for a Telegram approval decision"""
        if not self._running or self._loop is None or self._bot is None:
            return None

        self._approval_seq += 1
        approval_id = str(self._approval_seq)
        future: concurrent.futures.Future = concurrent.futures.Future()

        async def _setup() -> None:
            """Send the request and register its waiting future"""
            message_id = await self._send_approval_message(
                text=text,
                approval_id=approval_id,
            )
            self._pending_approvals[approval_id] = (future, message_id)

        try:
            asyncio.run_coroutine_threadsafe(
                coro=_setup(),
                loop=self._loop,
            ).result(timeout=10.0)
        except Exception as error:
            logger.opt(exception=True).warning(f"Telegram approval setup failed: {error}")
            return None

        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            self._pending_approvals.pop(approval_id, None)
            logger.info(f"Telegram approval timed out: id={approval_id}")
            return None
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram approval wait failed: {error}")
            return None

    async def _bot_send(self, text: str, reply_markup=None) -> int | None:
        """Send message chunks immediately and return the last identifier"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return None

        chunks = split_html_for_telegram(text=text)
        last_id: int | None = None

        for index, chunk in enumerate(chunks):
            if index == len(chunks) - 1:
                markup = reply_markup
            else:
                markup = None
            try:
                message = await bot.send_message(
                    chat_id=self._chat_id,
                    text=chunk,
                    disable_web_page_preview=True,
                    reply_markup=markup,
                )
                last_id = message.message_id
            except Exception as error:
                logger.opt(exception=True).warning(f"Telegram direct send failed: {error}")
                return last_id

            await asyncio.sleep(delay=_SEND_INTERVAL)

        return last_id

    async def send_immediate(self, text: str, reply_markup=None) -> int | None:
        """Send a message outside the batching queue"""
        return await self._bot_send(text=text, reply_markup=reply_markup)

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

            logger.opt(exception=True).debug(f"Telegram edit failed: {error}")
            return False

    async def pin_message_by_id(self, message_id: int) -> bool:
        """Pin one sent message"""
        bot = self._bot

        if not self._running or bot is None or self._chat_id is None:
            return False

        try:
            await bot.pin_chat_message(
                chat_id=self._chat_id,
                message_id=message_id,
                disable_notification=True,
            )
            return True
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram pin failed: {error}")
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
            logger.opt(exception=True).debug(f"Telegram unpin failed: {error}")

    def schedule_coro(self, coro) -> None:
        """Schedule bridge work from another thread"""
        if not self._running or self._loop is None:
            coro.close()
            return

        try:
            asyncio.run_coroutine_threadsafe(
                coro=coro,
                loop=self._loop,
            ).add_done_callback(fn=_done_wrap)
        except Exception as error:
            coro.close()
            logger.opt(exception=True).debug(f"Telegram coroutine scheduling failed: {error}")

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
            logger.opt(exception=True).debug(f"Telegram inline edit failed: {error}")

    async def _run_typing(self):
        """Refresh the typing action while active"""
        try:
            while self._running:
                try:
                    await cast(Bot, self._bot).send_chat_action(
                        chat_id=cast(int, self._chat_id),
                        action="typing",
                    )
                except Exception as error:
                    logger.opt(exception=True).debug(f"Telegram typing action failed: {error}")

                await asyncio.sleep(delay=4)
        except asyncio.CancelledError:
            raise

    def start_typing(self) -> None:
        """Start the typing action task"""
        if not self._running or self._loop is None or self.is_silent_turn:
            return

        self.agent_busy = True

        if self._typing_task and not self._typing_task.done():
            return

        try:
            asyncio.run_coroutine_threadsafe(
                coro=self._spawn_typing(),
                loop=self._loop,
            )
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram typing start scheduling failed: {error}")

    async def _spawn_typing(self) -> None:
        """Create the typing action task on the bridge loop"""
        self._typing_task = asyncio.create_task(coro=self._run_typing(), name="tg-typing")

    def stop_typing(self) -> None:
        """Stop the typing action task"""
        self.agent_busy = False
        task = self._typing_task

        if task is None:
            return
        self._typing_task = None

        if self._loop is None:
            return

        try:
            self._loop.call_soon_threadsafe(task.cancel)
        except Exception as error:
            logger.opt(exception=True).debug(f"Telegram typing stop failed: {error}")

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
                logger.opt(exception=True).debug(f"Telegram test session close failed: {error}")


def _done_wrap(future) -> None:
    """Report an exception raised by a scheduled coroutine"""
    try:
        error = future.exception(timeout=1.0)
    except Exception as error:
        logger.opt(exception=True).debug(f"Telegram scheduled coroutine inspection failed: {error}")
        return

    if error is not None:
        logger.opt(exception=error).debug(f"Telegram scheduled coroutine failed: {error}")


_bridge: TelegramBridge | None = None


def get_bridge() -> TelegramBridge:
    """Return the process-wide bridge and create it on first use"""
    global _bridge

    if _bridge is None:
        _bridge = TelegramBridge()

    return _bridge
