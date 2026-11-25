import json
from io import StringIO
from unittest.mock import patch

import pytest
from rich.console import Console

from necli.application.workspace_context import get_working_dir
from necli.interfaces.cli.ui.agent import stream_view

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


def _extract(body, tool_name):
    """Extract the live title argument from a new preview stream"""
    preview = stream_view.ToolArgumentPreview()
    preview.update(body=body)
    return stream_view.extract_tool_argument(tool_name=tool_name, preview=preview)


def _render(body, tool_name):
    """Render the first frame of a tool preview"""
    return stream_view.prepare_tool_preview(
        body=body, tool_name=tool_name, primary=_extract(body=body, tool_name=tool_name),
        workdir=get_working_dir(),
    ).render(elapsed=0)


@pytest.mark.parametrize(
    ("tool_name", "key", "value"),
    [
        ("create_file", "path", "src/example.py"),
        ("patch_file", "path", "src/example.py"),
        ("docx", "path", "report.docx"),
        ("pptx", "path", "slides.pptx"),
        ("shell", "command", "pwd"),
        ("web_search", "queries", ["first", "second"]),
        ("web_fetch", "urls", ["https://example.com"]),
        ("search_sessions", "query", "session query"),
        ("skill", "name", "example"),
        ("poll", "question", "Choose an option"),
        ("subagent", "role", "implement"),
        ("tasks", "id", "bg-1"),
        ("expand_tool_result", "id", "result-1"),
    ],
)
@pytest.mark.parametrize("complete", [False, True])
def test_tool_preview_decodes_only_primary_argument(tool_name, key, value, complete):
    """Keep accumulated secondary arguments out of preview decoding"""
    body = json.dumps(obj={key: value, "content": "x" * 50000})

    if not complete:
        body = body[:-5]

    with patch.object(target=stream_view._JsonString, attribute="read", autospec=True, side_effect=stream_view._JsonString.read) as read:
        primary = _extract(body=body, tool_name=tool_name)

    expected = value

    if isinstance(value, list):
        expected = ", ".join(value)
        assert read.call_count == len(value)
    else:
        assert read.call_count == 1

    assert primary == (key, expected)
    assert all(call.args[0].position < 80 for call in read.call_args_list)


@pytest.mark.parametrize("tool_name", ["create_file", "patch_file"])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"path":"src/example', ("path", "src/example")),
        ('{"path":"src/example\\', ("path", "src/example")),
        ('{"path":"src/\\u0444\\u0430\\u0439\\u043b.py","content":"', ("path", "src/файл.py")),
        ('{"path":"src/quoted\\\"name.py","content":"', ("path", 'src/quoted"name.py')),
        ('{"path":"C:\\\\work\\\\example.py","content":"', ("path", "C:\\work\\example.py")),
        ('{"content":"sample","path":"src/example.py"}', ("path", "src/example.py")),
        ('  { "path" : "src/example.py", "content": "  ', ("path", "src/example.py")),
        ('{"path":"', None),
        ('{"pa', None),
        ("", None),
    ],
)
def test_file_preview_handles_partial_and_escaped_paths(tool_name, body, expected):
    """Preserve path previews across partial JSON and escaped filename characters"""
    assert _extract(body=body, tool_name=tool_name) == expected


@pytest.mark.parametrize("expanded", [False, True])
@pytest.mark.parametrize(
    ("tool_name", "key", "value"),
    [
        ("create_file", "path", "src/example.py"),
        ("docx", "path", "report.docx"),
        ("web_search", "queries", ["first", "second"]),
    ],
)
def test_tool_preview_rendering_preserves_expansion(monkeypatch, expanded, tool_name, key, value):
    """Show raw arguments only when the live tool preview is expanded"""
    monkeypatch.setattr(target=stream_view, name="is_expanded_preview", value=lambda: expanded)
    body = json.dumps(obj={key: value, "content": "unfinished content"})[:-2]
    rendered = _render(body=body, tool_name=tool_name)
    parts = list(rendered.renderables)

    if isinstance(value, list):
        expected = ", ".join(value)
    else:
        expected = value

    assert expected in parts[0].plain
    assert "unfinished content" not in parts[0].plain

    if expanded:
        assert len(parts) == 2
        assert parts[1].plain == body
    else:
        assert len(parts) == 1


@pytest.mark.parametrize("expanded", [False, True])
def test_shell_preview_stays_on_one_terminal_row(monkeypatch, expanded):
    """Keep the decoded shell command to one row even in a narrow terminal"""
    monkeypatch.setattr(target=stream_view, name="is_expanded_preview", value=lambda: expanded)
    command = 'printf "%s\\n" "hello"\nprintf "%s" "' + "x" * 130
    body = json.dumps(obj={"background": False, "command": command})[:-2]
    rendered = _render(body=body, tool_name="shell")
    (header,) = rendered.renderables
    assert 'printf "%s\\n" "hello" printf "%s"' in header.plain

    console = Console(file=StringIO(), width=55)

    with console.capture() as captured:
        console.print(rendered)

    (line,) = captured.get().splitlines()
    assert 'printf "%s\\n" "hello"' in line


@pytest.mark.parametrize("expanded", [False, True])
def test_patch_preview_shows_only_path(monkeypatch, expanded):
    """Show only the target path while a patch is being written in either mode"""
    monkeypatch.setattr(target=stream_view, name="is_expanded_preview", value=lambda: expanded)
    body = '{"path":"sample.py","patches":[{"find":"first","replace":"new'
    rendered = _render(body=body, tool_name="patch_file")
    (header,) = rendered.renderables

    assert header.plain.partition("(")[2] == "sample.py)"


def test_list_preview_does_not_decode_fourth_item():
    """Stop list decoding once the visible items and overflow marker are known"""
    body = json.dumps(obj={"queries": ["first", "second", "third", "x" * 50000]})
    with patch.object(target=stream_view._JsonString, attribute="read", autospec=True, side_effect=stream_view._JsonString.read) as read:
        primary = _extract(body=body, tool_name="web_search")

    assert primary == ("queries", "first, second, third, …")
    assert read.call_count == 3


@pytest.mark.parametrize(
    ("tool_name", "body", "expected"),
    [
        ("shell", '{"command":"pwd"}', ("command", "pwd")),
        ("shell", "pwd", ("command", "pwd")),
        ("web_search", '{"queries":["first","second"]}', ("queries", "first, second")),
        ("web_search", '{"queries":["first', ("queries", "first")),
        ("web_search", '{"queries":[]}', None),
        ("web_search", '{"queries":["first","second","third"]}', ("queries", "first, second, third")),
        ("web_search", '{"queries":["first","second","third","fourth"]}', ("queries", "first, second, third, …")),
        ("web_fetch", '{"urls":["https://example.com', ("urls", "https://example.com")),
        ("docx", '{"path":"report.docx","blocks":["unfinished', ("path", "report.docx")),
        ("shell", '{"command":"printf \\\"hello\\\\n\\\""}', ("command", 'printf "hello\\n"')),
        ("shell", '{"command":"echo unfinished', ("command", "echo unfinished")),
        ("poll", '{"question":"Pick \\u0061n option', ("question", "Pick an option")),
        ("plan", '{"action":"create","steps":[', ("action", "create")),
        ("custom", '{"action":42}', ("action", "42")),
        ("custom", '{"path":{},"action":"inspect"}', ("action", "inspect")),
        ("custom", '{"path":null,"action":"inspect"}', ("action", "inspect")),
        ("custom", '{"path":"","action":"inspect"}', ("action", "inspect")),
        ("custom", '{"name":"sample","path":"src/example.py"}', ("path", "src/example.py")),
        ("tasks", '{"id":', None),
    ],
)
def test_tool_previews_decode_scalar_and_list_arguments(tool_name, body, expected):
    """Render complete and partial primary arguments without decoding other fields"""
    assert _extract(body=body, tool_name=tool_name) == expected


def test_growing_argument_waits_for_complete_escapes_and_resets_on_replacement():
    """Never expose a half escape or a high surrogate from a provisional string"""
    preview = stream_view.ToolArgumentPreview()
    body = '{"command":"start'

    for delta, expected in [
        ("\\", "start"), ("nnext", "start\nnext"),
        ("\\uD8", "start\nnext"), ("3D", "start\nnext"),
        ("\\", "start\nnext"), ("uDE", "start\nnext"),
        ("80", "start\nnext🚀"), (r'\"', 'start\nnext🚀"'),
        ('end"}', 'start\nnext🚀"end'),
    ]:
        body += delta
        preview.update(body=body)
        assert stream_view.extract_tool_argument(tool_name="shell", preview=preview) == ("command", expected)

    preview.update(body='{"command":"replacement')
    assert stream_view.extract_tool_argument(tool_name="shell", preview=preview) == ("command", "replacement")
