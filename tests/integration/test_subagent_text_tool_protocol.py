import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from necli.application.model_access import ApplicationModelAccess
from necli.application.prompts.runtime_events import format_runtime_event
from necli.core.models.agent_events import SubagentProgressEvent
from necli.core.models.tools import ToolResult
from necli.infrastructure.providers.base import BaseProvider
from necli.infrastructure.providers.model_gateway import ProviderModelGateway
from necli.infrastructure.tools.files.read import TOOL
from tests.agent.subagents.test_injected_boundaries import worker


@pytest.mark.parametrize(argnames="role, mode", argvalues=[
    ("scout", "recover"), ("scout", "protocol_error"),
    ("implement", "recover"), ("implement", "protocol_error"), ("implement", "extended_research"),
    ("verify", "recover"), ("verify", "protocol_error"), ("verify", "extended_research"),
    ("merge", "recover"), ("merge", "protocol_error"), ("merge", "extended_research"),
    ("scout", "format_reminders"), ("implement", "format_reminders"), ("verify", "format_reminders"),
    ("scout", "report_after_tools"), ("implement", "report_after_tools"), ("verify", "report_after_tools"),
    ("merge", "plain_answer"),
])
def test_worker_recovers_native_calls_or_reports_protocol_error_over_http(tmp_path, mode, role):
    """Exercise malformed streamed XML, native execution and bounded failure over HTTP"""
    requests = []

    if role == "scout":
        final = "FINDINGS\nCompleted"
    elif role == "verify":
        final = "CHECKED\nSource inspected\nGOAL\nOUTSTANDING\nnone"
    elif role == "merge":
        final = "Merge completed"
    else:
        final = "IMPLEMENTATION\nCompleted\nCHANGED\nnone\nVERIFICATION\nChecked"

    call_count = 26

    class Handler(BaseHTTPRequestHandler):
        """Serve fragmented tool-protocol responses and record subsequent conversation state"""

        def log_message(self, format, *args):
            """Keep fixture HTTP access messages out of test output"""
            return None

        def do_POST(self):
            """Stream malformed XML until corrected or a native tool result is supplied"""
            payload = json.loads(s=self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(payload)
            self.send_response(code=200)
            self.send_header(keyword="Content-Type", value="text/event-stream")
            self.end_headers()

            if mode == "plain_answer":
                deltas = [{"content": "Completed without report headings"}]
                reason = "stop"
            elif mode == "report_after_tools":
                if len(requests) == 1:
                    deltas = [{"tool_calls": [{
                        "index": 0, "id": "native-0", "type": "function",
                        "function": {"name": "read", "arguments": json.dumps(obj={"path": "module.py"})},
                    }]}]
                    reason = "tool_calls"
                else:
                    if len(requests) == 2:
                        deltas = [{"content": ""}]
                    elif len(requests) == 3:
                        deltas = [{"content": "I stopped using tools"}]
                    else:
                        deltas = [{"content": final}]

                    reason = "stop"
            elif mode == "format_reminders":
                if len(requests) <= 6:
                    deltas = [{"content": "Completed without report headings"}]
                else:
                    deltas = [{"content": final}]

                reason = "stop"
            elif mode != "protocol_error" and len(requests) == 2:
                deltas = [{"tool_calls": [{
                    "index": index, "id": f"native-{index}", "type": "function",
                    "function": {"name": "read", "arguments": json.dumps(obj={"path": f"{index}.py"})},
                } for index in range(call_count)]}]
                reason = "tool_calls"
            elif mode == "extended_research" and len(requests) == 3:
                deltas = [{"tool_calls": [{
                    "index": index, "id": f"extra-{index}", "type": "function",
                    "function": {"name": "read", "arguments": json.dumps(obj={"path": f"extra-{index}.py"})},
                } for index in range(12)]}]
                reason = "tool_calls"
            elif (mode == "recover" and len(requests) == 3) or (mode == "extended_research" and len(requests) == 4):
                deltas = [{"content": final}]
                reason = "stop"
            else:
                deltas = [{"content": part} for part in (
                    "<", "tool_", "call>read<arg_key>path</arg_key><arg_value>/project/file",
                )]
                reason = "stop"

            events = [{"choices": [{"index": 0, "delta": delta}]} for delta in deltas]
            events.append({"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]})

            for event in events:
                self.wfile.write(b"data: " + json.dumps(obj=event).encode() + b"\n\n")

            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    server = ThreadingHTTPServer(server_address=("127.0.0.1", 0), RequestHandlerClass=Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider = BaseProvider(model="fixture", streaming=True)
    provider._api_credentials = [{"key": "fixture"}]
    provider._api_url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    settings = Mock()
    settings.get.side_effect = lambda *, key, default=None: default
    access = ApplicationModelAccess(
        schema_provider=lambda **kwargs: [],
        gateway=ProviderModelGateway(provider_factory=lambda **kwargs: provider, settings=settings),
    )
    runner = worker(tmp_path=tmp_path, model_access=access)
    runner.role = role
    runner.catalog = Mock(descriptors=Mock(return_value=[TOOL.descriptor]))
    runner.executor.execute.return_value = ToolResult(name="read", status="ok", output="tool content")

    try:
        result = asyncio.run(main=runner.run())
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    if mode == "plain_answer":
        assert result == ("Completed without report headings", 1, None)
        assert len(requests) == 1
        runner.executor.execute.assert_not_awaited()
        runner.diagnostics.record.assert_not_called()
        return

    if mode == "report_after_tools":
        assert result == (final, 4, None)
        assert len(requests) == 4
        runner.executor.execute.assert_awaited_once()
        assert requests[1]["messages"][-1] == {
            "role": "tool", "content": "tool content", "tool_call_id": "native-0",
        }
        assert requests[2]["messages"][-2] == {"role": "assistant", "content": ""}
        assert requests[3]["messages"][-2] == {"role": "assistant", "content": "I stopped using tools"}
        assert requests[2]["messages"][-1] == requests[3]["messages"][-1]
        assert requests[2]["messages"][-1]["role"] == "user"
        assert requests[3]["tools"] == requests[0]["tools"]
        events = [call.kwargs["event"] for call in runner.event_sink.emit.call_args_list]
        assert [(event.kind, event.text) for event in events if event.kind in {"done", "error"}] == [
            ("done", final),
        ]
        return

    if mode == "format_reminders":
        assert result == (final, 7, None)
        assert len(requests) == 7
        runner.executor.execute.assert_not_awaited()

        if role == "scout":
            headings = "FINDINGS"
            issues = "missing heading FINDINGS"
        elif role == "implement":
            headings = "IMPLEMENTATION, CHANGED, VERIFICATION"
            issues = "missing heading IMPLEMENTATION; missing heading CHANGED; missing heading VERIFICATION"
        else:
            headings = "CHECKED, GOAL, OUTSTANDING"
            issues = "missing heading CHECKED; missing heading GOAL; missing heading OUTSTANDING"

        reminder = (
            "Continue the task with the appropriate tool call, or return your final answer in the required format. "
            f"Required standalone headings: {headings}. Format warnings: {issues}"
        )

        for payload in requests[1:]:
            assert payload["tools"] == requests[0]["tools"]
            assert payload["messages"][-1] == {
                "role": "user",
                "content": format_runtime_event(kind="final_answer_format", content=reminder),
            }

        warnings = [
            call.kwargs for call in runner.diagnostics.record.call_args_list
            if call.kwargs["event_name"] == "subagent.final_answer_format"
        ]
        assert len(warnings) == 6
        assert all(warning["level"] == "WARNING" for warning in warnings)
        assert all(warning["message"] == reminder for warning in warnings)
        return

    expected_requests = 3

    if mode == "extended_research":
        expected_requests = 4

    assert len(requests) == expected_requests, result
    assert requests[0]["tools"][0]["function"]["name"] == "read"
    assert requests[1]["messages"][-1] == {
        "role": "user",
        "content": format_runtime_event(
            kind="tool_call_format",
            content="Your previous response printed tool-call markup or a JSON envelope as text instead of calling a tool. Call the available functions through the native tool-call channel. Do not print XML tags, tool JSON or invented batching wrappers. If the task is complete, return ordinary text with the required final-answer headings",
        ),
    }
    events = [call.kwargs["event"] for call in runner.event_sink.emit.call_args_list]
    chunks = [event.text for event in events if isinstance(event, SubagentProgressEvent) and event.kind == "chunk"]
    assert not any("<arg_key>" in chunk or "/project/file" in chunk for chunk in chunks)

    if mode != "protocol_error":
        if mode == "recover":
            assert result == (final, 2, None)
            assert runner.executor.execute.await_count == call_count
        else:
            assert result == (final, 3, None)
            assert runner.executor.execute.await_count == 38

        if role != "scout":
            assert requests[2]["messages"][-1] == {
                "role": "tool", "content": "tool content", "tool_call_id": "native-25",
            }
            assert [message for message in requests[-1]["messages"] if message["role"] == "user"] == [
                {"role": "user", "content": "task"}, requests[1]["messages"][-1],
            ]

        assert requests[2]["tools"] == requests[0]["tools"]
        assert [message for message in requests[2]["messages"] if message["role"] == "tool"] == [
            {"role": "tool", "content": "tool content", "tool_call_id": f"native-{index}"}
            for index in range(call_count)
        ]
    else:
        assert result == (
            "", 1,
            "_TextToolCallError: Tool calls must use native function calls, not textual XML tool-call markup",
        )
        runner.executor.execute.assert_not_awaited()
