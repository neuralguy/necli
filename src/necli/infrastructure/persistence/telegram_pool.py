from __future__ import annotations

import errno
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import BinaryIO

from necli.core.models.telegram import TelegramBot, TelegramOwner, TelegramPoolEntry
from necli.infrastructure.persistence.windows_acl import secure_private_path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class FileTelegramLease:
    """Keep an operating-system lock alive for one bot reservation"""

    def __init__(self, *, bot: TelegramBot, handle: BinaryIO, repository: SqliteTelegramPool) -> None:
        """Own the locked descriptor and the catalog snapshot"""
        self.bot = bot
        self._handle = handle
        self._repository = repository

    def set_state(self, *, state: str) -> None:
        """Publish a transport state under the held reservation"""

        with self._repository.transaction() as connection:
            connection.execute(
                "UPDATE owners SET state = ? WHERE bot_id = ?",
                (state, self.bot.bot_id),
            )

    def set_chat_id(self, *, chat_id: int) -> None:
        """Save discovered authorization without releasing the bot reservation"""

        with self._repository.transaction() as connection:
            connection.execute(
                "UPDATE bots SET chat_id = ? WHERE bot_id = ?",
                (chat_id, self.bot.bot_id),
            )

    def release(self) -> None:
        """Close the descriptor so the kernel releases exclusive ownership"""
        self._handle.close()


class SqliteTelegramPool:
    """Store a fresh shared catalog with kernel-enforced bot ownership"""

    def __init__(self, *, directory: Path) -> None:
        """Create the catalog and private lock directory"""
        self._directory = directory
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

        if os.name == "nt":
            secure_private_path(path=directory, directory=True)

        self._database = directory / "pool.sqlite3"

        if os.name == "nt":
            for existing in (self._database, *directory.glob("pool.sqlite3-*")):
                if existing.exists():
                    secure_private_path(path=existing)

        with closing(sqlite3.connect(database=self._database, timeout=10)) as connection:
            connection.executescript(
                "CREATE TABLE IF NOT EXISTS bots ("
                "bot_id INTEGER PRIMARY KEY, name TEXT NOT NULL, token TEXT NOT NULL, chat_id INTEGER);"
                "CREATE TABLE IF NOT EXISTS owners ("
                "bot_id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL, pid INTEGER NOT NULL, "
                "workdir TEXT NOT NULL, state TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS migrations (name TEXT PRIMARY KEY);"
                "CREATE TABLE IF NOT EXISTS topics (bot_id INTEGER, chat_id INTEGER, workdir TEXT, "
                "thread INTEGER, session_id TEXT NOT NULL, automatic INTEGER NOT NULL, "
                "PRIMARY KEY (bot_id, chat_id, workdir, thread), UNIQUE (bot_id, chat_id, workdir, session_id));"
            )

        if os.name == "nt":
            secure_private_path(path=self._database)

            for sidecar in self._directory.glob("pool.sqlite3-*"):
                secure_private_path(path=sidecar)
        else:
            os.chmod(path=self._database, mode=0o600)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialize catalog changes and ownership snapshots across processes"""

        with closing(sqlite3.connect(database=self._database, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("BEGIN IMMEDIATE")

            with connection:
                yield connection

    def topics(self, *, bot_id: int, chat_id: int, workdir: str) -> dict[int, tuple[str, bool]]:
        """Read the workspace's private topics under the bot lease"""
        with closing(sqlite3.connect(database=self._database, timeout=10)) as connection:
            rows = connection.execute(
                "SELECT thread, session_id, automatic FROM topics WHERE bot_id=? AND chat_id=? AND workdir=?",
                (bot_id, chat_id, workdir),
            )
            return {thread: (session_id, bool(automatic)) for thread, session_id, automatic in rows}

    def bind_topic(self, *, bot_id: int, chat_id: int, workdir: str, thread: int, session_id: str | None, automatic: bool) -> None:
        """Atomically move a session between topics or forget a deleted topic"""
        with self.transaction() as connection:
            if session_id is None:
                connection.execute(
                    "DELETE FROM topics WHERE bot_id=? AND chat_id=? AND workdir=? AND thread=?",
                    (bot_id, chat_id, workdir, thread),
                )
            else:
                connection.execute(
                    "INSERT OR REPLACE INTO topics (bot_id,chat_id,workdir,thread,session_id,automatic) VALUES (?,?,?,?,?,?)",
                    (bot_id, chat_id, workdir, thread, session_id, automatic),
                )

    def _lock(self, *, bot_id: int) -> BinaryIO | None:
        """Try to lock a stable file without waiting for another instance"""
        handle = (self._directory / f"{bot_id}.lock").open(mode="a+b")

        try:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        except OSError as error:
            handle.close()

            if error.errno in (errno.EACCES, errno.EAGAIN):
                return None

            raise
        except BaseException:
            handle.close()
            raise

        return handle

    def list_bots(self) -> list[TelegramPoolEntry]:
        """Read live reservations and ignore metadata left by dead processes"""
        entries = []

        with self.transaction() as connection:
            rows = connection.execute("SELECT * FROM bots ORDER BY bot_id").fetchall()

            for row in rows:
                handle = self._lock(bot_id=row["bot_id"])
                occupied = handle is None
                owner = None

                if handle is not None:
                    handle.close()
                else:
                    metadata = connection.execute(
                        "SELECT instance_id, pid, workdir, state FROM owners WHERE bot_id = ?",
                        (row["bot_id"],),
                    ).fetchone()

                    if metadata is not None:
                        owner = TelegramOwner(**dict(metadata))

                entries.append(TelegramPoolEntry(
                    bot=TelegramBot(**dict(row)), occupied=occupied, owner=owner,
                ))

        return entries

    def save(self, *, bot: TelegramBot) -> None:
        """Persist an unowned bot without overwriting another process's catalog"""

        with self.transaction() as connection:
            handle = self._lock(bot_id=bot.bot_id)

            if handle is None:
                raise RuntimeError("Bot is owned by another instance")

            with handle:
                connection.execute(
                    "INSERT INTO bots VALUES (?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET "
                    "name = excluded.name, token = excluded.token, chat_id = excluded.chat_id",
                    (bot.bot_id, bot.name, bot.token, bot.chat_id),
                )

    def delete(self, *, bot_id: int) -> None:
        """Delete a catalog entry only when its transport is unowned"""

        with self.transaction() as connection:
            handle = self._lock(bot_id=bot_id)

            if handle is None:
                raise RuntimeError("Bot is owned by another instance")

            with handle:
                connection.execute("DELETE FROM bots WHERE bot_id = ?", (bot_id,))
                connection.execute("DELETE FROM owners WHERE bot_id = ?", (bot_id,))

    def acquire(self, *, bot_id: int, owner: TelegramOwner) -> FileTelegramLease | None:
        """Reserve a fresh catalog snapshot before any Telegram request"""

        with self.transaction() as connection:
            row = connection.execute("SELECT * FROM bots WHERE bot_id = ?", (bot_id,)).fetchone()

            if row is None:
                return None

            handle = self._lock(bot_id=bot_id)

            if handle is None:
                return None

            try:
                connection.execute(
                    "INSERT INTO owners VALUES (?, ?, ?, ?, ?) ON CONFLICT(bot_id) DO UPDATE SET "
                    "instance_id = excluded.instance_id, pid = excluded.pid, "
                    "workdir = excluded.workdir, state = excluded.state",
                    (bot_id, owner.instance_id, owner.pid, owner.workdir, owner.state),
                )
                connection.commit()
            except BaseException:
                handle.close()
                raise

            return FileTelegramLease(bot=TelegramBot(**dict(row)), handle=handle, repository=self)

    def migrate(self, *, bot: TelegramBot | None) -> None:
        """Transactionally import the legacy bot without repeating migration"""

        with self.transaction() as connection:
            migrated = connection.execute(
                "SELECT 1 FROM migrations WHERE name = 'single_bot'",
            ).fetchone()

            if migrated is not None:
                return

            if bot is not None:
                connection.execute(
                    "INSERT OR IGNORE INTO bots VALUES (?, ?, ?, ?)",
                    (bot.bot_id, bot.name, bot.token, bot.chat_id),
                )

            connection.execute("INSERT INTO migrations VALUES ('single_bot')")
