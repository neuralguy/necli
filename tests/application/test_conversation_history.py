import json
from types import SimpleNamespace

import pytest

from necli.application.conversation import ApiSession
from necli.application.history_mapper import (
    build_native_tool_messages,
    close_pending_native_tool_calls,
    restore_api_session_history,
)
from necli.application.model_images import _build_multimodal_content, replace_images_with_text
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.providers import ModelCapabilities


class _Conversation:
    """Expose model capabilities for gateway tests"""

    capabilities = ModelCapabilities(streaming=False)


class _Gateway:
    """Record selected models and return one conversation"""

    def __init__(self):
        self.selections = []

    def open(self, *, selection):
        self.selections.append(selection)
        return _Conversation()


class _PersistedMessage:
    """Represent one persisted history message with the canonical tool_calls field"""

    def __init__(self, role, content, attachments=None, tool_results=None, tool_calls=None):
        self.role = role
        self.content = content
        self.attachments = attachments or []
        self.tool_results = tool_results or []
        self.tool_calls = tool_calls or []


class _PersistedSession:
    """Provide active messages and compression metadata"""

    def __init__(self, messages, latest_compression=None):
        self.active_messages = messages
        self.latest_compression = latest_compression
        self.id = "persisted-session"


def test_session_requires_gateway_and_exposes_gateway_capabilities():
    gateway = _Gateway()

    with pytest.raises(TypeError):
        ApiSession(provider_id="provider", model_id="model")

    session = ApiSession(provider_id="provider", model_id="model", gateway=gateway)

    assert session.capabilities == ModelCapabilities(streaming=False)
    assert gateway.selections[0].provider_id == "provider"
    assert gateway.selections[0].model_id == "model"


def test_sessions_keep_independent_explicit_state():
    """Keep history isolated between explicitly supplied sessions"""
    gateway = _Gateway()
    first = ApiSession(provider_id="p", model_id="one", gateway=gateway)
    second = ApiSession(provider_id="p", model_id="two", gateway=gateway)
    first.add_user(content="first")
    second.add_user(content="second")
    assert first.messages[0].content == "first"
    assert second.messages[0].content == "second"


def test_close_pending_native_calls_appends_matching_results():
    session = ApiSession(provider_id="p", model_id="m", gateway=_Gateway())
    session.messages.append(
        AIMessage(content="", tool_calls=[{"id": "call-1", "name": "shell", "args": {}}])
    )
    assert close_pending_native_tool_calls(api_session=session, reason="cancelled") == 1

    result = session.messages[-1]
    assert isinstance(result, ToolMessage)
    assert result.tool_call_id == "call-1"
    assert result.content == "(skipped: cancelled)"


def test_build_native_tool_messages_preserves_canonical_call_identity():
    record = {"call": {"id": "call-2"}}
    messages = build_native_tool_messages(
        pending_calls=[{"id": "call-2", "name": "shell"}],
        tool_results=[
            {
                "name": "shell",
                "command": "pwd",
                "output": "/tmp",
                "execution_record": record,
            }
        ],
    )

    assert len(messages) == 1
    assert messages[0].tool_call_id == "call-2"
    assert messages[0].additional_kwargs["execution_record"] is record
    assert messages[0].content == "/tmp"


def test_restore_keeps_system_order_tool_pairs_and_attachment_descriptions():
    persisted = _PersistedSession(
        [
            _PersistedMessage("system", "initial instructions"),
            _PersistedMessage(
                "user", "inspect", attachments=[{"is_image": True, "description": "a chart"}]
            ),
            _PersistedMessage("assistant", "checking"),
            _PersistedMessage(
                "tool_call", json.dumps([{"id": "call-3", "name": "shell", "args": {}}])
            ),
            _PersistedMessage("tool_result", "$ pwd\n/work"),
            _PersistedMessage("system", "continue safely"),
            _PersistedMessage("user", "next"),
            _PersistedMessage("assistant", "done"),
        ],
        latest_compression=SimpleNamespace(summary="older context"),
    )
    active = ApiSession(provider_id="p", model_id="m", gateway=_Gateway())
    loaded = restore_api_session_history(session=persisted, api_session=active)

    assert loaded == 9
    from necli.application.prompts.runtime_events import format_runtime_event
    assert isinstance(active.messages[0], HumanMessage)
    assert active.messages[0].additional_kwargs["synthetic"] is True
    assert active.messages[0].content == format_runtime_event("compressed_context", "older context")
    assert active.messages[1].content == "initial instructions"
    assert isinstance(active.messages[2], HumanMessage)
    assert "<image_descriptions>\na chart\n</image_descriptions>" in active.messages[2].content
    assert isinstance(active.messages[3], AIMessage)
    assert active.messages[3].tool_calls[0]["id"] == "call-3"
    assert isinstance(active.messages[4], ToolMessage)
    assert active.messages[4].tool_call_id == "call-3"
    assert isinstance(active.messages[5], HumanMessage)
    assert active.messages[5].content == "continue safely\n\nnext"


def test_multimodal_builder_uses_acquired_images_and_replacement_keeps_text():
    """Combine acquired image parts with text and preserve fallback text"""
    received = []

    def read_images(*, image_paths):
        """Record acquisitions and supply encoded image content"""
        received.extend(image_paths)
        return [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,aW1hZ2U="}}]

    content = _build_multimodal_content(
        text="describe", image_paths=["chart.jpg"], read_images=read_images
    )
    assert received == ["chart.jpg"]
    message = HumanMessage(content=content)

    assert content[0] == {"type": "text", "text": "describe"}
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert replace_images_with_text([message], "image description") is True
    assert message.content == [
        {"type": "text", "text": "describe"},
        {"type": "text", "text": "image description"},
    ]


@pytest.mark.parametrize("caption", ["", "What does this do?"])
def test_restore_uploaded_text_appends_attachment_after_caption(*, caption):
    """Replay a stored upload even when the original message had no caption"""
    persisted = _PersistedSession([
        _PersistedMessage("user", caption, attachments=[{"name": "a&b.py", "uploaded_file": True, "text": "1: pass"}]),
    ])
    active = ApiSession(provider_id="p", model_id="m", gateway=_Gateway())
    attachment = '<attachment name="a&amp;b.py">\n1: pass\n</attachment>'
    assert restore_api_session_history(session=persisted, api_session=active) == 1
    assert active.messages[0].content == "\n\n".join(filter(None, (caption, attachment)))


def test_restore_image_attachments_uses_run_local_image_reader():
    images = []

    def read_images(*, image_paths):
        images.extend(image_paths)
        return [{"type": "image_url", "image_url": {"url": "data:image/png;base64,dGVzdA=="}}]

    persisted = _PersistedSession(
        [
            _PersistedMessage(
                "user",
                "What is this?",
                attachments=[
                    {"path": "/tmp/previous.png", "is_image": True},
                ],
            ),
        ]
    )
    active = ApiSession(provider_id="p", model_id="m", gateway=_Gateway(), read_images=read_images)
    assert restore_api_session_history(session=persisted, api_session=active) == 1
    assert images == ["/tmp/previous.png"]
    assert active.messages[0].additional_kwargs["image_paths"] == ["/tmp/previous.png"]
    assert active.messages[0].content == [
        {"type": "text", "text": "What is this?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,dGVzdA=="}},
    ]


def test_restore_image_attachments_without_reader_keeps_explicit_reference():
    persisted = _PersistedSession(
        [
            _PersistedMessage(
                "user",
                "What is this?",
                attachments=[
                    {"path": "/tmp/previous.png", "is_image": True},
                ],
            ),
        ]
    )
    active = ApiSession(provider_id="p", model_id="m", gateway=_Gateway())
    assert restore_api_session_history(session=persisted, api_session=active) == 1
    assert "What is this?" in active.messages[0].content
    assert (
        "[Previous image attachment unavailable: /tmp/previous.png]" in active.messages[0].content
    )


def test_restore_handles_deleted_historical_image_without_losing_text():
    def read_images(*, image_paths):
        raise FileNotFoundError(image_paths[0])

    persisted = _PersistedSession(
        [
            _PersistedMessage(
                "user",
                "Describe this",
                attachments=[{"path": "/tmp/deleted.jpg", "is_image": True}],
            ),
        ]
    )
    active = ApiSession(provider_id="p", model_id="m", gateway=_Gateway(), read_images=read_images)
    restore_api_session_history(session=persisted, api_session=active)
    assert "Describe this" in active.messages[0].content
    assert "unavailable: /tmp/deleted.jpg" in active.messages[0].content
