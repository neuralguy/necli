from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict


class ResultCache:
    """Store recently used complete tool outputs in a thread-safe bounded cache"""

    def __init__(self) -> None:
        """Initialize an empty result cache"""
        self._entries: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    def store(self, *, text: str) -> str:
        """Store complete output text and return its content-derived identifier"""
        result_id = hashlib.sha256(string=text.encode(encoding="utf-8")).hexdigest()[:10]

        with self._lock:
            if result_id in self._entries:
                self._entries.move_to_end(key=result_id)
                return result_id

            self._entries[result_id] = text

            if len(self._entries) > 200:
                self._entries.popitem(last=False)

        return result_id

    def get(self, *, result_id: str) -> str | None:
        """Return cached output text and mark it as recently used when found"""
        with self._lock:
            value = self._entries.get(result_id)

            if value is not None:
                self._entries.move_to_end(key=result_id)

            return value

    def size(self) -> int:
        """Return the number of cached outputs"""
        with self._lock:
            return len(self._entries)
