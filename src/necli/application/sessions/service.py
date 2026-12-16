import asyncio
from collections.abc import Callable
from copy import deepcopy
from threading import RLock

from necli.application.sessions.session import Session
from necli.core.models.archive import ArchiveReference
from necli.core.models.session import ArchivedMessage, Message, SessionSnapshot
from necli.core.ports.pricing import PricingCatalog
from necli.core.ports.session import SessionRepository
from necli.core.ports.tokens import TokenCounter


def snapshot_session(*, session: Session) -> SessionSnapshot:
    """Capture one aggregate for persistence"""
    metadata = dict(vars(session))
    metadata.pop("messages")
    metadata.pop("id")
    metadata.pop("accounting")
    metadata.pop("token_counter")
    metadata.pop("_cost_cache")
    metadata.pop("on_message")
    metadata.pop("archive_payloads")
    metadata.pop("notes_dirty")
    metadata.pop("pending_subagent_runs")
    return SessionSnapshot(session_id=session.id, messages=tuple(deepcopy(x=session.messages)), metadata=deepcopy(x=metadata))


def restore_session(*, snapshot: SessionSnapshot, pricing: PricingCatalog, token_counter: TokenCounter) -> Session:
    """Restore aggregate state from a snapshot"""
    session = Session(session_id=snapshot.session_id, pricing=pricing, token_counter=token_counter)
    vars(session).update(deepcopy(x=snapshot.metadata))
    session.id = snapshot.session_id
    session.messages = list(deepcopy(x=snapshot.messages))
    session._cost_cache = None
    return session


class SessionService:
    """Own aggregate persistence and repository locations"""

    def __init__(self, *, repository: SessionRepository, pricing: PricingCatalog, token_counter: TokenCounter):
        """Store repository, pricing, and token-counting dependencies"""
        self.repository = repository
        self.pricing = pricing
        self.token_counter = token_counter
        self._lock = RLock()
        self._pending_subagent_events: dict[Session, list[dict]] = {}
        self._compression_saves: set[Session] = set()

    def create(self, *, working_dir: str = "") -> Session:
        """Create a new aggregate"""
        session = Session(working_dir=working_dir, pricing=self.pricing, token_counter=self.token_counter)
        self.track(session=session)
        return session

    def load(self, *, session_id: str) -> Session | None:
        """Restore an aggregate"""
        self._flush_subagent_events()
        snapshot = self.repository.load(session_id=session_id)

        if snapshot is None:
            return None

        session = restore_session(snapshot=snapshot, pricing=self.pricing, token_counter=self.token_counter)
        session.on_message = self.record_message
        session.archive_payloads = lambda *, payloads: self.archive_payloads(session_id=session.id, payloads=payloads)
        return session

    def history_size(self, *, session_id: str) -> int:
        """Estimate persisted history bytes without restoring an aggregate"""
        return self.repository.history_size(session_id=session_id)

    def track(self, *, session: Session) -> None:
        """Attach incremental persistence to the current aggregate"""
        if session.on_message == self.record_message:
            return

        if session.messages:
            self.save(session=session)

        session.on_message = self.record_message
        session.archive_payloads = lambda *, payloads: self.archive_payloads(session_id=session.id, payloads=payloads)

    def _commit_events(self, *, session: Session, events: tuple[dict, ...] = ()) -> None:
        """Commit pending worker events followed by any new dialogue events under the session lock"""
        pending = self._pending_subagent_events.get(session, ())

        if not pending and not events:
            return

        if pending and session.notes_dirty:
            self.repository.save_notes(session_id=session.id, session=session)
            session.notes_dirty = False

        session.journal_position = self.repository.append_events(session_id=session.id, events=(*pending, *events))
        self._pending_subagent_events.pop(session, None)

    def _flush_subagent_events(self) -> None:
        """Publish live worker progress before a repository-wide read"""
        with self._lock:
            for session in tuple(self._pending_subagent_events):
                self._commit_events(session=session)

    def append_event(self, *, session: Session, event: dict) -> None:
        """Apply worker progress immediately and batch its journal writes"""
        with self._lock:
            if event["kind"].startswith("subagent_"):
                session.apply_subagent_progress(event=event)
                pending = self._pending_subagent_events.setdefault(session, [])
                pending.append(event)

                if len(pending) >= 10:
                    self._commit_events(session=session)
            else:
                self._commit_events(session=session, events=(event,))

    def record_message(self, *, session: Session, message: Message, token_updates: dict[str, int] | None = None) -> None:
        """Commit a new message together with any reconciled input tokens"""
        event = {
            "kind": "message",
            "message": message.to_dict(),
            "metadata": {"id": session.id, "title": session.title, "working_dir": session.working_dir,
                         "created_at": session.created_at, "updated_at": session.updated_at,
                         "last_provider_input": session.last_provider_input},
        }

        if token_updates:
            event["token_updates"] = token_updates

        with self._lock:
            self.append_event(session=session, event=event)
            session.notes_dirty = True

    def _apply_saved_snapshot(self, *, session: Session, snapshot: SessionSnapshot, persisted: SessionSnapshot | None) -> None:
        """Release persisted payloads without replacing newer journaled activity"""
        if persisted is None:
            return

        archived = {message.id: message for message in persisted.messages if isinstance(message, ArchivedMessage)}
        session.messages[:] = [archived.get(message.id, message) for message in session.messages]
        task_runs = {run["id"]: run for run in persisted.metadata["task_runs"]}
        session.task_runs[:] = [task_runs.get(run["id"], run) for run in session.task_runs]
        session.subagent_runs[:len(snapshot.metadata["subagent_runs"])] = persisted.metadata["subagent_runs"]

        if session.journal_position == snapshot.metadata["journal_position"] and session not in self._pending_subagent_events:
            finished = {
                (worker["run_id"], worker["index"]): worker
                for worker in persisted.metadata["subagent_activity"] if worker.get("finished", False)
            }
            session.subagent_activity[:] = [finished.get((worker["run_id"], worker["index"]), worker) for worker in session.subagent_activity]

    def save(self, *, session: Session) -> None:
        """Persist an aggregate and compact its incremental messages"""
        with self._lock:
            if session in self._compression_saves:
                self._commit_events(session=session)
                return

            self._commit_events(session=session)
            snapshot = snapshot_session(session=session)
            session.notes_dirty = False

            try:
                persisted = self.repository.save(snapshot=snapshot)
            except Exception:
                session.notes_dirty = True
                raise

            self._apply_saved_snapshot(session=session, snapshot=snapshot, persisted=persisted)

    async def save_compression(self, *, session: Session, apply: Callable[[Session], None]) -> None:
        """Persist a detached compression snapshot before publishing its active context"""
        with self._lock:
            self._commit_events(session=session)
            snapshot = snapshot_session(session=session)
            self._compression_saves.add(session)

        def persist() -> tuple[Session, SessionSnapshot | None]:
            """Validate the new boundary and write its snapshot without live mutations"""
            compressed = restore_session(snapshot=snapshot, pricing=self.pricing, token_counter=self.token_counter)
            apply(compressed)

            try:
                persisted = self.repository.save(snapshot=snapshot_session(session=compressed))
            except Exception as error:
                try:
                    self.repository.save(snapshot=snapshot)
                except Exception as rollback_error:
                    raise error from rollback_error

                raise
            return compressed, persisted

        try:
            compressed, persisted = await asyncio.to_thread(persist)

            with self._lock:
                self._apply_saved_snapshot(session=session, snapshot=snapshot, persisted=persisted)
                session.compressions = compressed.compressions
                session.compression_error = compressed.compression_error
                session._cost_cache = None
                session.last_provider_input = compressed.last_provider_input
                session.updated_at = max(session.updated_at, compressed.updated_at)

                if session.journal_position == snapshot.metadata["journal_position"]:
                    session.notes_dirty = False
        finally:
            with self._lock:
                self._compression_saves.remove(session)

    async def save_subagent_run(self, *, session: Session, run_id: str) -> tuple[ArchiveReference, ...]:
        """Checkpoint detached completion details without blocking the event loop on archival I/O"""
        with self._lock:
            self._commit_events(session=session)
            completion = deepcopy(x=session.pending_subagent_runs.pop(run_id))
            session_id = session.id

        archive = await asyncio.to_thread(self.repository.append_subagent_run, session_id=session_id, run_id=run_id, completion=completion)

        with self._lock:
            session.apply_subagent_archive(task=archive.task, terminal=archive.terminal)

        return archive.telegram

    def archive_payloads(self, *, session_id: str, payloads: tuple[dict, ...]) -> tuple[ArchiveReference, ...]:
        """Commit immutable details without holding the live journal lock"""
        return tuple(
            ArchiveReference(session_id=session_id, key=key, read=self.repository.read_payload)
            for key in self.repository.archive_payloads(session_id=session_id, payloads=payloads)
        )

    def rename(self, *, session: Session, user_text: str) -> None:
        """Rename a new session through repository-owned identity"""
        with self._lock:
            self._commit_events(session=session)
            session.id = self.repository.rename(session_id=session.id, user_text=user_text)

    def delete(self, *, session_id: str) -> None:
        """Delete a saved session"""
        with self._lock:
            self.repository.delete(session_id=session_id)

            for session in tuple(self._pending_subagent_events):
                if session.id == session_id:
                    del self._pending_subagent_events[session]

    def location(self, *, session: Session, create: bool = False):
        """Return the repository-owned location"""
        return self.repository.location(session_id=session.id, create=create)

    def list_sessions(self, *, limit: int = 20, fast: bool = False) -> list[dict]:
        """Query persisted summaries"""
        self._flush_subagent_events()
        return self.repository.list_sessions(limit=limit, fast=fast)

    def get_statistics(self, *, days: int | None = None) -> dict:
        """Query usage statistics"""
        self._flush_subagent_events()
        return self.repository.get_statistics(days=days)
