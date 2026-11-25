from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.web.web_fetch import execute_web_fetch


def test_web_fetch_records_network_read(monkeypatch):
    """Check a successful page fetch records the requested network read"""
    monkeypatch.setattr(
        "necli.infrastructure.tools.web.web_fetch._fetch_pages",
        lambda *, urls, raw: {urls[0]: ("Example", "page")},
    )

    result = execute_web_fetch(
        call=ToolCall(
            command="fetch",
            tool_name="web_fetch",
            args={"urls": ["https://example.test"], "raw": False},
        )
    )

    assert result.output == "1. https://example.test:\nTitle - Example\nContent - page"
    assert len(result.effects) == 1
    assert result.effects[0].kind == "network_read"
    assert result.effects[0].resource == "https://example.test"
