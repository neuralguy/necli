import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest

from necli.application.frontend.dependencies import FrontendServices
from necli.application.sessions.session import Session
from necli.application.telegram_pool import TelegramPoolService


class TelegramTopics:
    """Resolve private threads independently of the single running conversation"""

    def __init__(self, *, pool: TelegramPoolService, bot: Bot, username: str, chat_id: int, services: FrontendServices) -> None:
        """Scope topic identities to the reserved bot, authorized chat and workspace"""
        self.bot = bot
        self.username = username
        self.chat_id = chat_id
        self.services = services
        self.repository = pool.repository
        self.workdir = str(services.runtime.working_directory.resolve())
        self.thread = ContextVar("telegram_thread", default=0)
        self.lock = asyncio.Lock()
        self.uploads: dict[int, Session] = {}

    def bindings(self) -> dict[int, tuple[str, bool]]:
        """Include the unthreaded conversation under the local root key"""
        return self.repository.topics(bot_id=self.bot.id, chat_id=self.chat_id, workdir=self.workdir)

    def bind(self, *, thread: int, session_id: str | None, automatic: bool = False) -> None:
        """Persist a session identity and whether its topic still needs a title"""
        self.repository.bind_topic(
            bot_id=self.bot.id, chat_id=self.chat_id, workdir=self.workdir,
            thread=thread, session_id=session_id, automatic=automatic,
        )

    def find(self, *, session_id: str) -> int | None:
        """Locate a saved conversation without relying on mutable titles"""
        for thread, (saved, _) in self.bindings().items():
            if saved == session_id:
                return thread

        return None

    def prepare(self, *, thread: int, preview: str, automatic: bool = False, upload: bool = False) -> Session:
        """Resolve the attachment directory and stabilize the first request's session ID"""
        sessions = self.services.sessions
        binding = self.bindings().get(thread)
        session = self.uploads.pop(thread, None)

        if binding is not None:
            saved, automatic = binding

            if session is None:
                session = self.services.runtime.session

                if session.id != saved:
                    session = sessions.load(session_id=saved)

        if session is None:
            session = sessions.create(working_dir=self.workdir)

        if preview and not session.message_count:
            sessions.rename(session=session, user_text=preview)

        if binding is None or binding[0] != session.id:
            self.bind(thread=thread, session_id=session.id, automatic=automatic)

        if upload and not session.message_count:
            self.uploads[thread] = session

        return session

    async def name_first_turn(self, *, thread: int, session: Session, preview: str) -> None:
        """Name only implicitly created topics and respect subsequent manual edits"""
        if not thread or self.bindings().get(thread) != (session.id, True):
            return

        name = ' '.join((session.title or preview).split())[:128]

        try:
            await self.bot.edit_forum_topic(chat_id=self.chat_id, message_thread_id=thread, name=name)
        except TelegramAPIError as error:
            self.services.diagnostics.record(level="warning", event_name="telegram.topic.rename_failed", message="Не удалось назвать тему", values={"exception": error})

        self.bind(thread=thread, session_id=session.id)

    async def delete(self, *, session_id: str, thread: int, busy: Callable[[], bool], reset_active: Callable[[], Awaitable[None]] | None) -> bool:
        """Remove a confirmed pair only while it is still bound and idle"""
        async with self.lock:
            if busy() or not thread or self.find(session_id=session_id) != thread:
                return False

            try:
                await self.bot.delete_forum_topic(chat_id=self.chat_id, message_thread_id=thread)
            except TelegramBadRequest as error:
                if 'thread not found' not in error.message.lower() and 'topic_id_invalid' not in error.message.lower():
                    raise

            runtime = self.services.runtime
            sessions = self.services.sessions

            if runtime.session.id == session_id:
                if reset_active is not None:
                    await reset_active()
                else:
                    await sessions.new_chat(agent_run=runtime.agent_run, working_dir=self.workdir)
                    self.services.permissions.reset_session()
                    runtime.agent_run.context.skills.reset()

            sessions.delete(session_id=session_id)
            self.bind(thread=thread, session_id=None)
            self.uploads.pop(thread, None)

            if session_id in self.services.pinned.get_pinned():
                self.services.pinned.toggle(sid=session_id)

            return True

    async def _create(self, *, title: str, session_id: str | None) -> int:
        """Create a native topic and bind it before releasing the topic lock"""
        topic = await self.bot.create_forum_topic(chat_id=self.chat_id, name=' '.join(title.split())[:128])
        thread = topic.message_thread_id

        if session_id is None:
            self.prepare(thread=thread, preview="", automatic=True)
        else:
            self.bind(thread=thread, session_id=session_id)

        return thread

    async def ensure_thread(self, *, title: str, session_id: str) -> None:
        """Assign a topic to a live terminal session that has no Telegram destination"""
        async with self.lock:
            if self.find(session_id=session_id) is None:
                await self._create(title=title, session_id=session_id)

    async def open(self, *, title: str, session_id: str | None = None) -> str:
        """Return a native link, creating a topic only when no live link exists"""
        async with self.lock:
            if session_id is not None:
                if self.services.sessions.load(session_id=session_id) is None:
                    raise ValueError("Session not found")

                thread = self.find(session_id=session_id)

                if thread == 0:
                    return f"https://t.me/{self.username}"

                if thread is not None:
                    try:
                        await self.bot.send_chat_action(chat_id=self.chat_id, message_thread_id=thread, action="typing")
                    except TelegramBadRequest as error:
                        if 'thread not found' not in error.message.lower() and 'topic_id_invalid' not in error.message.lower():
                            raise
                    else:
                        return f"https://t.me/{self.username}/{thread}"

            thread = await self._create(title=title, session_id=session_id)
            return f"https://t.me/{self.username}/{thread}"
