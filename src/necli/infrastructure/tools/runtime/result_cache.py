from __future__ import annotations

import hashlib
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path


class ResultCache:
    """Store recently used complete tool outputs in a thread-safe bounded cache"""

    def __init__(self) -> None:
        """Initialize an empty result cache"""
        self._entries: OrderedDict[str, Path] = OrderedDict()
        self._storage = tempfile.TemporaryDirectory()
        self._lock = threading.Lock()

    def store(self, *, text: str) -> str:
        """Store complete output text and return its content-derived identifier"""
        data = text.encode(encoding="utf-8")
        result_id = hashlib.sha256(string=data).hexdigest()[:10]

        with self._lock:
            if result_id in self._entries:
                self._entries.move_to_end(key=result_id)
                return result_id

            path = Path(self._storage.name) / result_id
            path.write_bytes(data=data)
            self._entries[result_id] = path

            if len(self._entries) > 200:
                _, evicted_path = self._entries.popitem(last=False)
                evicted_path.unlink()

        return result_id

    def get(self, *, result_id: str) -> str | None:
        """Return cached output text and mark it as recently used when found"""
        with self._lock:
            path = self._entries.get(result_id)

            if path is None:
                return None

            value = path.read_bytes().decode(encoding="utf-8")
            self._entries.move_to_end(key=result_id)
            return value

    def close(self) -> None:
        """Remove owned temporary outputs without waiting for garbage collection"""
        with self._lock:
            self._entries.clear()
            self._storage.cleanup()

    def size(self) -> int:
        """Return the number of cached outputs"""
        with self._lock:
            return len(self._entries)
