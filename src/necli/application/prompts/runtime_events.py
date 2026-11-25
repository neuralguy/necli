"""Single envelope and provenance for NeCLI-generated model-visible events."""

from necli.core.models.provider_messages import HumanMessage

EVENT_PREFIX = "[NECLI EVENT: "
EVENT_SUFFIX = "[END NECLI EVENT]"


def format_runtime_event(kind: str, content: str = "") -> str:
    """Wrap a runtime event without pretending to be a system instruction."""
    if not kind or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in kind):
        raise ValueError(f"Invalid runtime event kind: {kind!r}")
    content = content.strip()
    if content:
        return f"{EVENT_PREFIX}{kind}]\n{content}\n{EVENT_SUFFIX}"
    return f"{EVENT_PREFIX}{kind}]\n{EVENT_SUFFIX}"


def is_runtime_event(content: str) -> bool:
    """Recognize an event in persisted history, including nested user context."""
    return content.startswith(EVENT_PREFIX) and EVENT_SUFFIX in content


def runtime_user_message(kind: str, content: str = "") -> HumanMessage:
    """Create an ordinary user-role message with an explicit synthetic origin."""
    return HumanMessage(
        content=format_runtime_event(kind, content),
        additional_kwargs={"synthetic": True, "origin": {"kind": "necli-runtime-event", "event": kind}},
    )


def event_user_message(content: str) -> HumanMessage:
    """Re-create a synthetic runtime message from its already formatted body."""
    if not is_runtime_event(content):
        raise ValueError("Not a NeCLI runtime event")
    return HumanMessage(content=content, additional_kwargs={"synthetic": True, "origin": {"kind": "necli-runtime-event"}})
