import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.agent import ModelSelection
from necli.core.models.providers import ProviderCapabilities, ProviderCommand, ProviderDescriptor, ProviderView, UsageSnapshot
from necli.core.models.session import Message
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.interfaces.shared.localization import Localization
from necli.interfaces.telegram.bridge import TelegramBridge, split_html_for_telegram


def test_session_replay_matches_live_status_with_numbered_repeated_tool_calls(tmp_path):
    """Queue user previews and final answers without internal events or extra answer chunks"""
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    services = SimpleNamespace(settings=settings, sessions=SimpleNamespace(location=lambda *, session: tmp_path))
    bridge = TelegramBridge(services=services, localization=Localization(settings=settings), diagnostics=None)
    bridge._running = True
    bridge._send_queue = asyncio.Queue()
    call = ToolCall(id="read-1", command="read", tool_name="read", args={"path": "src/<file>"})
    second_call = ToolCall(id="read-2", command="read", tool_name="read", args={"path": "src/missing"})
    result = ToolResult(name="read", status="ok", output="", data={"line_count": 12})
    failed = ToolResult(name="read", status="error", output="missing")
    finish_call = ToolCall(id="finish-1", command="finish", tool_name="finish")
    finish = ToolResult(name="finish", status="ok", output="Complete " * 800)
    session = SimpleNamespace(messages=[
        Message(role="user", content="Request <file>"),
        Message(role="assistant", content="I will inspect the file", usage={"input": 100, "cache_read": 20, "output": 20}),
        Message(role="tool_call", content="", tool_calls=[{"id": "read-1", "name": "read"}, {"id": "read-2", "name": "read"}]),
        Message(role="tool_result", content="", tool_results=[
            {"execution_record": ToolExecutionRecord(call=call, result=result, round_index=1).to_dict()},
            {"execution_record": ToolExecutionRecord(call=second_call, result=failed, round_index=1).to_dict()},
        ]),
        Message(role="user", content="internal event", synthetic=True),
        Message(role="assistant", content="", usage={"input": 200, "cache_read": 100, "output": 800}),
        Message(role="tool_call", content="", tool_calls=[{"id": "finish-1", "name": "finish"}]),
        Message(role="tool_result", content="", tool_results=[
            {"execution_record": ToolExecutionRecord(call=finish_call, result=finish, round_index=2).to_dict()},
        ]),
        Message(role="assistant", content=finish.output, usage={"input": 200, "cache_read": 100, "output": 800}),
        Message(role="user", content="Unfinished request"),
        Message(role="assistant", content="I will inspect again"),
        Message(role="tool_call", content="read"),
    ])

    bridge._task_status_text = "📨 <i>task — Request &lt;file&gt;</i>"
    bridge.update_task_status(request=True, input_tokens=100, cache_tokens=20, output_tokens=20)
    bridge.record_tool_result(call=call, result=result)
    bridge.record_tool_result(call=second_call, result=failed)
    bridge.update_task_status(request=True, input_tokens=200, cache_tokens=100, output_tokens=800)
    bridge.update_task_status(request=True)

    bridge.send_session_history(session=session)

    preview, markup = bridge._send_queue.get_nowait()
    assert markup is None
    assert preview == bridge._task_status_summary()
    assert preview.splitlines()[-2:] == ["1. 📖 src/&lt;file&gt; · 12 lines", "2. 📖 src/missing ✗"]
    final, markup = bridge._send_queue.get_nowait()
    assert markup is None
    assert final == split_html_for_telegram(text="Complete " * 799 + "Complete", max_length=4095)[0] + "…"
    assert split_html_for_telegram(text=final) == [final]
    assert bridge._send_queue.empty()


@pytest.mark.parametrize(
    "capabilities,provider_id,initial_usage,updated_usage,initial_line,updated_line",
    [
        (ProviderCapabilities(auth_kind="oauth", usage_reporting=True), "oauth-account", {},
         {"five_hour_remaining_percent": 0, "remaining_percent": 37.5},
         "<b>Quota remaining:</b> —", "<b>Quota remaining:</b> 5h: 0% · Week: 37.5%"),
        (ProviderCapabilities(), "api", {"balance": 12.5}, {"balance": 0},
         "<b>Balance:</b> 12.5$", "<b>Balance:</b> 0$"),
        (ProviderCapabilities(composite=True), "routers", {"balance": 12.5}, {"balance": 3},
         "<b>Balance:</b> 12.5$", "<b>Balance:</b> 3$"),
    ],
)
async def test_replay_preserves_live_provider_status_and_completion_order(
    tmp_path, capabilities, provider_id, initial_usage, updated_usage, initial_line, updated_line,
):
    """Refresh the provider line in Telegram and preserve the completed card in history"""
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    model = ModelSelection(provider_id=provider_id, model_id="selected-model")
    provider = ProviderView(
        descriptor=ProviderDescriptor(id=provider_id, name=provider_id, capabilities=capabilities),
        enabled=True, base_url="", models=(), default_model=model.model_id, streaming=True,
        prompt_cache=False, prompt_cache_default=False, authenticated=True, status="authenticated",
    )
    providers = Mock()
    providers.get_provider.return_value = provider
    providers.usage.return_value = UsageSnapshot(provider_id=provider_id, values=initial_usage)
    providers.execute.return_value = initial_usage.get("balance")
    services = SimpleNamespace(
        settings=settings, sessions=SimpleNamespace(location=lambda *, session: tmp_path),
        providers=providers,
    )
    bridge = TelegramBridge(services=services, localization=Localization(settings=settings), diagnostics=None)
    bridge._running = True
    bridge._send_queue = asyncio.Queue()
    bridge.send_immediate = AsyncMock(return_value=42)
    bridge.pin_message_by_id = AsyncMock()
    refreshed = asyncio.Event()
    bridge.edit_message_text_by_id = AsyncMock(side_effect=lambda **kwargs: refreshed.set())
    prompt = Message(role="user", content="Read two files")
    first = ToolCall(id="first", command="read", tool_name="read", args={"path": "first.txt"})
    second = ToolCall(id="second", command="read", tool_name="read", args={"path": "second.txt"})
    result = ToolResult(name="read", status="ok", output="")
    session = SimpleNamespace(messages=[prompt, Message(role="tool_result", content="", tool_results=[
        {"execution_record": ToolExecutionRecord(call=first, result=result, round_index=1).to_dict()},
        {"execution_record": ToolExecutionRecord(call=second, result=result, round_index=1).to_dict()},
    ]), Message(role="assistant", content="Done")])

    await bridge.begin_user_task(text=prompt.content, session=session, message_id=prompt.id, model=model)
    sent = bridge.send_immediate.await_args.kwargs["text"]
    assert sent.splitlines()[1:] == [initial_line]

    if capabilities.usage_reporting:
        providers.schedule_usage_refresh.assert_called_once_with(provider_id=provider_id)
    else:
        providers.schedule_usage_refresh.assert_not_called()

    if capabilities.composite:
        providers.execute.assert_called_once_with(command=ProviderCommand(provider_id=model.model_id, action="router_balance"))
        providers.usage.assert_not_called()

    providers.usage.return_value = UsageSnapshot(provider_id=provider_id, values=updated_usage)
    providers.execute.return_value = updated_usage.get("balance")
    bridge.update_task_status(request=True, input_tokens=50, output_tokens=12)
    bridge.record_tool_result(call=second, result=result)
    bridge.record_tool_result(call=first, result=result)

    try:
        await asyncio.wait_for(fut=refreshed.wait(), timeout=5)
        live = bridge.edit_message_text_by_id.await_args.kwargs["text"]
        assert live.splitlines()[1] == updated_line
    finally:
        await bridge.end_turn()

    preview = bridge.edit_message_text_by_id.await_args.kwargs["text"]
    assert preview == live
    assert preview.splitlines()[-2:] == ["1. 📖 second.txt", "2. 📖 first.txt"]

    providers.usage.return_value = UsageSnapshot(provider_id=provider_id, values={"balance": 20})
    providers.execute.return_value = 20
    bridge.send_session_history(session=session)
    assert bridge._send_queue.get_nowait() == (preview, None)
    assert bridge._send_queue.get_nowait() == ("Done", None)
    assert bridge._send_queue.empty()
