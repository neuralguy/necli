"""Synchronize mutable configuration operations

Functions:
    synchronized: Decorates a function with a supplied reentrant lock
        decorate: Wraps one function with synchronized execution
            wrapper: Executes one invocation while holding the lock
    set_enabled: Updates an enabled flag by configuration item identifier
"""

from __future__ import annotations

from collections.abc import Callable, MutableMapping, Sequence
from functools import wraps
from typing import Any, ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")


def synchronized(lock: Any) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Return a decorator that serialises calls with the supplied re-entrant lock"""

    def decorate(func: Callable[P, R]) -> Callable[P, R]:
        """Wrap one function with synchronized execution"""

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            """Execute one invocation while holding the supplied lock"""
            with lock:
                return func(*args, **kwargs)

        return wrapper

    return decorate


def set_enabled(
    items: Sequence[MutableMapping[str, Any]], item_id: str, enabled: bool
) -> bool:
    """Set an item's enabled flag and report whether its identifier existed"""
    for item in items:
        if item.get("id") == item_id:
            item["enabled"] = enabled
            return True
    return False
