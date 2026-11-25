from __future__ import annotations

import base64
import hashlib
import os
import struct

DEFAULT_SPIN_COUNT = 100_000
MAX_SPIN_COUNT = 10_000_000


def _validated_spin(spin) -> int:
    if not isinstance(spin, int) or isinstance(spin, bool):
        raise ValueError("spinCount must be an integer")
    value = spin
    if value < 0 or value > MAX_SPIN_COUNT:
        raise ValueError(f"spinCount must be between 0 and {MAX_SPIN_COUNT}")
    return value


def _iterated_sha512(password: str, salt: bytes, spin: int) -> bytes:
    h = hashlib.sha512(salt + password.encode("utf-16-le")).digest()
    for i in range(spin):
        h = hashlib.sha512(h + struct.pack("<I", i)).digest()
    return h


def hash_protection_password(
    password: str, spin_count: int = DEFAULT_SPIN_COUNT
) -> dict:
    if not isinstance(password, str):
        raise ValueError("password must be a string")
    spin_count = _validated_spin(spin_count)
    salt = os.urandom(16)
    h = _iterated_sha512(password, salt, spin_count)
    return {
        "hash": base64.b64encode(h).decode(),
        "salt": base64.b64encode(salt).decode(),
        "spinCount": spin_count,
        "algorithmSid": 14,
    }
