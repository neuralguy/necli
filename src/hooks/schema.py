"""Define configuration records and execution results for event hooks

Objects:
    HookType: Restricts hook transport types to commands and HTTP requests

Classes:
    HookSpec: Stores one command or HTTP hook configuration and validates its target
        from_dict: Builds a hook specification from a configuration mapping
        validate: Ensures the configured command or URL is non-empty
    HookMatcher: Stores hooks grouped by a tool-name matcher
        from_dict: Builds a matcher group from a configuration mapping
    HookOutcome: Stores the combined effects produced by hooks for one event
        context_text: Returns non-empty additional context as one newline-separated string
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, cast

HookType = Literal["command", "http"]


@dataclass
class HookSpec:
    """Store one command or HTTP hook configuration"""

    type: HookType = "command"
    command: str = ""
    url: str = ""
    if_: str | None = None
    timeout: float = 30.0
    is_async: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HookSpec:
        """Build a hook specification from a configuration mapping"""
        hook_type = str(d.get("type", "command"))

        if hook_type not in ("command", "http"):
            raise ValueError(f"unsupported hook type: {hook_type!r}")

        timeout_value = d.get("timeout", 30)

        try:
            timeout = float(timeout_value)
        except (TypeError, ValueError):
            timeout = 30.0

        if timeout <= 0:
            timeout = 30.0

        headers_value = d.get("headers", {})

        if not isinstance(headers_value, dict):
            headers_value = {}

        if_value = d.get("if")

        if if_value:
            filter_rule = str(if_value)
        else:
            filter_rule = None

        return cls(
            type=cast(HookType, hook_type),
            command=str(d.get("command", "")),
            url=str(d.get("url", "")),
            if_=filter_rule,
            timeout=timeout,
            is_async=bool(d.get("async", False)),
            headers={str(key): str(value) for key, value in headers_value.items()},
        )

    def validate(self) -> None:
        """Ensure the configured command or URL is non-empty"""

        if self.type == "command" and not self.command.strip():
            raise ValueError("command hook requires non-empty 'command'")

        if self.type == "http" and not self.url.strip():
            raise ValueError("http hook requires non-empty 'url'")


@dataclass
class HookMatcher:
    """Store hooks grouped by a tool-name matcher"""

    matcher: str = "*"
    hooks: list[HookSpec] = field(default_factory=list)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HookMatcher:
        """Build a matcher group from a configuration mapping"""
        raw_hooks = d.get("hooks", [])

        if not isinstance(raw_hooks, list):
            raw_hooks = []

        hooks = [HookSpec.from_dict(hook) for hook in raw_hooks]
        matcher = str(d.get("matcher", "*") or "*")
        return cls(matcher=matcher, hooks=hooks)


@dataclass
class HookOutcome:
    """Store the combined effects produced by hooks for one event"""

    blocked: bool = False
    block_reason: str = ""
    additional_context: list[str] = field(default_factory=list)
    system_messages: list[str] = field(default_factory=list)
    stop: bool = False

    @property
    def context_text(self) -> str:
        """Return non-empty additional context as one newline-separated string"""
        return "\n".join(context for context in self.additional_context if context.strip())
