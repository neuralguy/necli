from unittest.mock import AsyncMock, Mock

import pytest

from necli.core.models.interaction import PollAnswer, PollRequest, PollStep
from necli.core.models.tools import ToolCall
from necli.infrastructure.tools.poll import TOOL, PollTool


@pytest.mark.asyncio
async def test_poll_formats_multi_step_answers():
    """Send typed steps to the injected port and render its submitted answers"""
    port = Mock(
        poll=AsyncMock(
            return_value=(
                PollAnswer(question="q1", selections=("first",)),
                PollAnswer(question="q2", selections=("second",)),
            )
        )
    )
    call = ToolCall(
        command="poll",
        tool_name="poll",
        args={
            "steps": [
                {"question": "q1", "options": ["first", "other"]},
                {"question": "q2", "options": ["second", "other"], "multiple": True},
            ]
        },
    )
    result = await PollTool(interaction_port=port).execute(call=call)

    port.poll.assert_awaited_once_with(
        request=PollRequest(
            steps=(
                PollStep(question="q1", options=("first", "other")),
                PollStep(question="q2", options=("second", "other"), multiple=True),
            )
        )
    )
    assert result.status == "ok"
    assert result.output == "Q: q1\nA: first\n\nQ: q2\nA: second"
    assert result.result_kind == "interaction"


@pytest.mark.parametrize(
    "selections,expected",
    [
        (("free text",), "free text"),
        (("first", "second"), "first, second"),
        ((), ""),
    ],
)
@pytest.mark.asyncio
async def test_poll_preserves_free_text_and_multiple_selections(selections, expected):
    """Preserve each returned selection without frontend-specific interpretation"""
    port = Mock(poll=AsyncMock(return_value=(PollAnswer(question="q", selections=selections),)))
    result = await PollTool(interaction_port=port).execute(
        call=ToolCall(
            command="poll",
            tool_name="poll",
            args={"steps": [{"question": "q", "options": ["first", "second"]}]},
        )
    )

    assert result.output == f"Q: q\nA: {expected}"


@pytest.mark.asyncio
async def test_poll_unbound_reports_unsupported_interaction():
    """Report an unsupported interface without constructing a frontend adapter"""
    result = await TOOL.handler(call=ToolCall(command="poll", tool_name="poll", args={"steps": []}))

    assert result.status == "error"
    assert result.result_kind == "interaction"
    assert result.output == "Poll interaction is unsupported in this interface"
