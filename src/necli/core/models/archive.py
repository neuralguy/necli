from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ArchiveReference:
    """Identify immutable repository-owned payload without caching its contents"""

    session_id: str
    key: str
    read: Callable[..., dict]

    def load(self) -> dict:
        """Read an isolated payload on demand"""
        return self.read(session_id=self.session_id, key=self.key)

    def __deepcopy__(self, memo: dict) -> ArchiveReference:
        """Share immutable addresses without copying repository state"""
        return self


class ArchivedMapping(dict):
    """Keep compact navigation facts while reading archived details on demand"""

    def __init__(self, *, metadata: dict, reference: ArchiveReference):
        """Store navigation metadata and an immutable payload address"""
        super().__init__(**metadata)
        self.reference = reference

    def __bool__(self) -> bool:
        """Keep unloaded mappings visible to consumers checking payload presence"""
        return True

    def __getitem__(self, key):
        """Read metadata directly or fetch an uncached payload field"""
        if key in self:
            return super().__getitem__(key)

        return self.reference.load()[key]

    def get(self, key, default=None):
        """Read optional metadata or an uncached payload field"""
        if key in self:
            return super().__getitem__(key)

        return self.reference.load().get(key, default)

    def materialize(self) -> dict:
        """Return all fields for explicit archive inspection"""
        return {**self.reference.load(), **dict(self)}

    def __deepcopy__(self, memo: dict) -> ArchivedMapping:
        """Copy navigation metadata without reading the archive"""
        return ArchivedMapping(metadata=deepcopy(x=dict(self), memo=memo), reference=self.reference)
