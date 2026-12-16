import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from necli.core.models.archive import ArchivedMapping, ArchiveReference
from necli.core.models.session import ArchivedMessage, Message
from necli.infrastructure.configuration.paths import safe_child_path
from necli.infrastructure.persistence.atomic import atomic_write_json, sync_directory


class SessionPayloads:
    """Own immutable session payloads referenced by the canonical history manifest"""

    def __init__(self, *, root: Path):
        """Store the repository root without keeping payload caches"""
        self.root = root
        self._pending_directories: set[Path] | None = None

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Synchronize payload directory entries before returning a batch of references"""
        directories: set[Path] = set()
        self._pending_directories = directories

        try:
            yield

            for directory in sorted(directories):
                sync_directory(directory=directory)
                sync_directory(directory=directory.parent)
        finally:
            self._pending_directories = None

    def _sync_payload_directory(self, *, directory: Path) -> None:
        """Synchronize this directory now or at the end of the current batch"""
        if self._pending_directories is None:
            sync_directory(directory=directory)
            sync_directory(directory=directory.parent)
        else:
            self._pending_directories.add(directory)

    def path(self, *, session_id: str, key: str) -> Path:
        """Resolve a payload within its owning session directory"""
        directory = safe_child_path(base=self.root, name=session_id)

        if directory is None:
            raise ValueError(f"Invalid session id: {session_id!r}")

        path = safe_child_path(base=directory / "payloads", name=key)

        if path is None:
            raise ValueError(f"Invalid payload key: {key!r}")

        return path

    def read(self, *, session_id: str, key: str) -> dict:
        """Read one complete payload without retaining it"""
        return json.loads(s=self.path(session_id=session_id, key=key).read_text(encoding="utf-8"))

    def write(self, *, session_id: str, payload: dict) -> str:
        """Synchronize an immutable payload before publishing its reference"""
        serialized = json.dumps(obj=payload, ensure_ascii=False, sort_keys=True)
        key = f"{hashlib.sha256(string=serialized.encode(encoding='utf-8')).hexdigest()}.json"
        path = self.path(session_id=session_id, key=key)

        if not path.exists():
            atomic_write_json(path=path, data=payload)

        self._sync_payload_directory(directory=path.parent)
        return key

    def reference(self, *, session_id: str, key: str) -> ArchiveReference:
        """Create an uncached reader for one immutable archive address"""
        return ArchiveReference(session_id=session_id, key=key, read=self.read)

    def adopt(self, *, session_id: str, reference: ArchiveReference) -> str:
        """Copy shared immutable payloads into an independently owned branch"""
        if reference.session_id == session_id:
            return reference.key

        source = self.path(session_id=reference.session_id, key=reference.key)
        target = self.path(session_id=session_id, key=reference.key)
        target.parent.mkdir(parents=True, exist_ok=True)

        if not target.exists():
            temporary = target.with_suffix(suffix=f".{uuid.uuid4().hex}.tmp")

            try:
                shutil.copyfile(src=source, dst=temporary)

                with temporary.open(mode="rb") as stream:
                    os.fsync(stream.fileno())

                os.replace(src=temporary, dst=target)
            finally:
                temporary.unlink(missing_ok=True)

        self._sync_payload_directory(directory=target.parent)
        return reference.key

    def encode_message(self, *, session_id: str, message: Message, archive: bool) -> dict:
        """Serialize accounting metadata separately from compressed message payloads"""
        if isinstance(message, ArchivedMessage) and message.archive_reference is not None:
            metadata = message.archive_metadata()
            key = self.adopt(session_id=session_id, reference=message.archive_reference)
            return {**metadata, "content": "", "archive_payload": key}

        payload = message.to_dict()

        if not archive:
            return payload

        key = self.write(session_id=session_id, payload=payload)
        metadata = {name: value for name, value in payload.items() if name not in {"content", "reasoning", "attachments", "tool_calls", "tool_results"}}
        metadata["archived_result_ids"] = [result.get("source_call_id", result.get("execution_record", {}).get("call", {}).get("id")) for result in payload.get("tool_results", [])]
        return {**metadata, "content": "", "archive_payload": key}

    def decode_message(self, *, session_id: str, data: dict) -> Message:
        """Restore a resident message or compact archive metadata"""
        if "archive_payload" not in data:
            return Message.from_dict(d=data)

        metadata = {name: value for name, value in data.items() if name not in {"content", "archive_payload"}}
        return ArchivedMessage(metadata=metadata, reference=self.reference(session_id=session_id, key=data["archive_payload"]))

    def encode_mapping(self, *, session_id: str, data: dict, fields: set[str]) -> dict:
        """Archive detailed mapping fields while retaining navigation metadata"""
        if isinstance(data, ArchivedMapping):
            key = self.adopt(session_id=session_id, reference=data.reference)
            return {**data, "archive_payload": key}

        key = self.write(session_id=session_id, payload=data)
        return {**{name: value for name, value in data.items() if name not in fields}, "archive_payload": key}

    def materialize(self, *, session_id: str, value):
        """Expand canonical references only for explicit complete archive reads"""
        if isinstance(value, list):
            return [self.materialize(session_id=session_id, value=item) for item in value]

        if not isinstance(value, dict):
            return value

        if "archive_payload" in value:
            payload = self.read(session_id=session_id, key=value["archive_payload"])
            metadata = {key: item for key, item in value.items() if key not in {"archive_payload", "content", "archived_result_ids"}}
            return self.materialize(session_id=session_id, value={**payload, **metadata})

        return {key: self.materialize(session_id=session_id, value=item) for key, item in value.items()}

    def decode_mapping(self, *, session_id: str, data: dict) -> dict:
        """Restore navigation facts without loading archived details"""
        if "archive_payload" not in data:
            return data

        return ArchivedMapping(metadata={name: value for name, value in data.items() if name != "archive_payload"}, reference=self.reference(session_id=session_id, key=data["archive_payload"]))
