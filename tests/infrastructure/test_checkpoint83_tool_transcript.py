import pytest

from necli.infrastructure.observability import loguru_sink


def test_transcript_routes_tool_result_to_tool_logger(monkeypatch):
    seen = []
    monkeypatch.setattr(loguru_sink, "log_tool_call", lambda **kw: seen.append(kw))
    loguru_sink.LoguruDiagnosticSink().transcript(
        role="tool",
        payload="file contents",
        values={"tool": "read", "args": {"path": "a.py"}, "call_id": "1"},
    )
    assert seen == [
        {
            "tool_name": "read",
            "args": {"path": "a.py"},
            "output": "file contents",
            "request_id": None,
        }
    ]


def test_transcript_rejects_unknown_role():
    with pytest.raises(ValueError, match="Unsupported transcript role"):
        loguru_sink.LoguruDiagnosticSink().transcript(role="other", payload="x", values={})
