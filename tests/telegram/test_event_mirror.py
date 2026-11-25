from __future__ import annotations

from necli.core.models.planning import Plan, PlanStep, StepStatus
from necli.core.models.tools import ToolCall, ToolResult
from necli.interfaces.telegram.event_mirror import (
    format_assistant,
    format_invocation,
    format_plan,
    format_reasoning,
    format_status,
    format_tool_result,
    format_user,
    tool_label_with_emoji,
    trunc,
)


class _Settings:
    """Provide explicit Telegram formatting settings"""

    def __init__(self, *, values=None):
        """Initialize configured values"""
        self.values = values or {}

    def get(self, *, key, default=None):
        """Read a configured value"""
        return self.values.get(key, default)


class _Localization:
    """Format localized Telegram durations"""

    def format_duration(self, *, seconds, decimal_seconds=False):
        """Format a duration using the default presentation rules"""
        from necli.interfaces.shared.localization import format_duration

        return format_duration(seconds=seconds, decimal_seconds=decimal_seconds)


def _settings(**values):
    """Construct explicit formatting settings"""
    return _Settings(values=values)


def _localization():
    """Construct a duration formatter"""
    return _Localization()


def test_format_user_renders_header_and_escapes_html() -> None:
    escaped_bold = "&" + "lt;" + "b" + "&" + "gt;"
    escaped_close = "&" + "lt;" + "/b" + "&" + "gt;"
    text = format_user(text="<b>bold</b> input")

    assert text.startswith("👤 <b>User</b>\n")
    assert escaped_bold + "bold" + escaped_close + " input" in text


def test_format_user_truncates_oversized_input() -> None:
    text = format_user(text="a" * 3000)

    assert len(text) < 1900
    assert "truncated" in text


def test_format_assistant_converts_markdown(monkeypatch) -> None:
    """The installed optional converter is invoked and its HTML is preserved."""
    import necli.interfaces.telegram.event_mirror as mirror

    seen = []

    def converter(text):
        seen.append(text)
        return "<b>bold</b> and <code>code</code>"

    monkeypatch.setattr(mirror, "telegram_format", converter)
    text = format_assistant(text="**bold** and `code`", cancelled=False, settings=_settings())
    assert seen == ["**bold** and `code`"]
    assert text == "<b>bold</b> and <code>code</code>"


def test_format_assistant_empty_text_returns_none() -> None:
    assert format_assistant(text="   ", cancelled=False, settings=_settings()) is None


def test_format_assistant_cancelled_marks_interrupted() -> None:
    text = format_assistant(text="", cancelled=True, settings=_settings())

    assert text is not None
    assert "[Interrupted]" in text
    assert "⏹" in text


def test_format_assistant_header_toggles(monkeypatch) -> None:
    headered = format_assistant(
        text="body",
        cancelled=False,
        settings=_settings(telegram_assistant_header=True),
    )

    assert headered is not None
    assert headered.startswith("🤖 <b>Assistant</b>\n")
    assert format_assistant(text="body", cancelled=False, settings=_settings()) == "body"


def test_format_status_maps_level_emoji() -> None:
    assert format_status(message="done", level="success").startswith("✅ ")
    assert format_status(message="careful", level="warning").startswith("⚠️ ")
    assert format_status(message="failed", level="error").startswith("❌ ")
    assert format_status(message="note", level="info").startswith("ℹ️ ")
    assert format_status(message="other", level="custom").startswith("• ")


def test_format_status_escapes_html() -> None:
    escaped_italic = "&" + "lt;" + "i" + "&" + "gt;"
    escaped_close = "&" + "lt;" + "/i" + "&" + "gt;"
    text = format_status(message="<i>x</i>", level="info")

    assert "<i>" not in text
    assert escaped_italic + "x" + escaped_close in text


def test_format_plan_renders_steps_and_progress() -> None:
    plan = Plan(
        goal="Ship it",
        steps=[
            PlanStep(title="First", status=StepStatus.DONE),
            PlanStep(title="Second", status=StepStatus.PENDING),
        ],
    )
    text = format_plan(plan=plan)

    assert text.startswith("📋 <b>Plan</b> [1/2]")
    assert "<i>Ship it</i>" in text
    assert "✅ <b>1.</b> First" in text
    assert "⏳ <b>2.</b> Second" in text


def test_format_tool_result_ok_without_io(monkeypatch) -> None:
    text = format_tool_result(
        call=ToolCall(command="ls", tool_name="shell", args={"command": "ls"}),
        result=ToolResult(name="shell", status="ok", output="file.txt", exit_code=0),
        settings=_settings(telegram_tool_io=False),
        localization=_localization(),
    )

    assert text == "✓ <b>💻 Shell</b>"


def test_format_tool_result_ok_with_io() -> None:
    text = format_tool_result(
        call=ToolCall(command="ls", tool_name="shell", args={"command": "ls"}),
        result=ToolResult(name="shell", status="ok", output="file.txt", exit_code=0),
        settings=_settings(),
        localization=_localization(),
    )

    assert text == "✓ <b>💻 Shell</b>\n<pre>$ ls</pre>\n<pre>file.txt</pre>"


def test_tool_result_error_renders_exit_code() -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(name="shell", status="error", output="boom", exit_code=3),
        settings=_settings(),
        localization=_localization(),
    )

    assert text.startswith("✗ <b>💻 Shell</b> · exit=3")
    assert "boom" in text


def test_tool_result_error_first_error_line_when_io_off(monkeypatch) -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(name="shell", status="error", output="first\nsecond", exit_code=1),
        settings=_settings(telegram_tool_io=False),
        localization=_localization(),
    )

    assert text.endswith("<i>first</i>")
    assert "second" not in text


def test_format_tool_result_shell_invocation_renders_command() -> None:
    text = format_tool_result(
        call=ToolCall(command="echo hi", tool_name="shell", args={"command": "echo hi"}),
        result=ToolResult(name="shell", status="ok", output="hi", exit_code=0),
        settings=_settings(),
        localization=_localization(),
    )

    assert "<pre>$ echo hi</pre>" in text


def test_format_tool_result_patch_stats() -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(
            name="patch_file",
            status="ok",
            output="patch completed",
            exit_code=0,
            patch_changes=[{"path": "file.txt"}, {"path": "file.txt"}, {"path": "file.txt"}],
            data={"changed_lines": 3, "added_lines": 5, "removed_lines": 2},
        ),
        settings=_settings(),
        localization=_localization(),
    )

    assert text.startswith("✓ <b>✏️ Patch</b> · ~3 +5 -2")


def test_format_tool_result_create_file_stats() -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(
            name="create_file",
            status="ok",
            output="Created file.txt",
            exit_code=0,
            data={"line_count": 42},
        ),
        settings=_settings(),
        localization=_localization(),
    )

    assert text.startswith("✓ <b>📄 Create</b> · 42 lines")


def test_format_tool_result_truncates_large_output() -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(name="shell", status="ok", output="x" * 3000, exit_code=0),
        settings=_settings(),
        localization=_localization(),
    )

    assert "truncated" in text
    assert len(text) < 2000


def test_format_tool_result_elapsed_suffix() -> None:
    text = format_tool_result(
        call=None,
        result=ToolResult(name="shell", status="ok", output="x", exit_code=0, elapsed=1.25),
        settings=_settings(),
        localization=_localization(),
    )

    assert text.startswith("✓ <b>💻 Shell</b> · 1.2s")


def test_format_invocation_lists_arguments() -> None:
    text = format_invocation(
        call=ToolCall(
            command="grep", tool_name="grep", args={"pattern": "x", "include": ["a.py", "b.py"]}
        )
    )

    assert text.startswith("<b>grep</b>")
    assert "pattern: <blockquote>x</blockquote>" in text
    assert "include: <blockquote>a.py, b.py</blockquote>" in text


def test_format_invocation_escapes_argument_markup() -> None:
    text = format_invocation(
        call=ToolCall(
            command="grep", tool_name="grep", args={"pattern": '<script>alert("x")</script>'}
        )
    )

    escaped_tag = "&" + "lt;" + "script" + "&" + "gt;"

    assert "<script>" not in text
    assert escaped_tag + "alert" in text


def test_tool_label_with_emoji_prefers_override() -> None:
    assert tool_label_with_emoji(tool_name="shell") == "💻 Shell"
    assert tool_label_with_emoji(tool_name="patch_file") == "✏️ Patch"


def test_tool_label_with_emoji_unknown_tool() -> None:
    assert tool_label_with_emoji(tool_name="no_such_tool") == "● No Such Tool"


def test_trunc_short_text_unchanged() -> None:
    assert trunc(text="short", limit=10) == "short"


def test_trunc_empty_text() -> None:
    assert trunc(text="", limit=10) == ""


def test_reasoning_formats_blockquote() -> None:
    text = format_reasoning(text="thinking hard")

    assert text is not None
    assert text.startswith("💭 <i>Thinking</i>\n<blockquote>")
    assert text.endswith("</blockquote>")
