from __future__ import annotations

from necli.application.context_pruner import prune_messages as _prune_messages
from necli.application.diagnostics import NullDiagnosticSink
from necli.core.models.effects import ContextRetention, ResourceEffect
from necli.core.models.provider_messages import AIMessage, HumanMessage, ToolMessage
from necli.core.models.tools import ToolCall, ToolExecutionRecord, ToolResult
from necli.infrastructure.tools.skill_tool import TOOL


def prune_messages(*args, **kwargs):
    """Bind a no-op diagnostics port for these behavior-focused tests."""
    return _prune_messages(*args, diagnostics=NullDiagnosticSink(), **kwargs)


def _read_call(call_id: str, path: str, offset: int, limit: int, body: str) -> list:
    """Build one AIMessage and ToolMessage pair with a canonical read effect"""
    result = ToolResult(
        name="read",
        status="ok",
        output=body,
        command="read",
        effects=(ResourceEffect(kind="read", resource=path, start=offset, end=offset + limit - 1),),
    )
    record = ToolExecutionRecord(
        call=ToolCall(command="read", tool_name="read", args={"path": path}, id=call_id),
        result=result,
        round_index=0,
    )

    return [
        AIMessage(
            content="",
            tool_calls=[{"id": call_id, "name": "read", "args": {"path": path}}],
        ),
        ToolMessage(
            content=body,
            tool_call_id=call_id,
            name="read",
            additional_kwargs={"execution_record": record.to_dict()},
        ),
    ]


def _generic_call(
    *, call_id: str, name: str, content: str, round_index: int, retention: str = "normal"
) -> list:
    """Build one generic tool result with canonical execution metadata"""
    record = ToolExecutionRecord(
        call=ToolCall(command=name, tool_name=name, id=call_id),
        result=ToolResult(name=name, status="ok", output=content, command=name),
        round_index=round_index,
        retention=ContextRetention(retention),
    )

    return [
        AIMessage(content="", tool_calls=[{"id": call_id, "name": name, "args": {}}]),
        ToolMessage(
            content=content,
            tool_call_id=call_id,
            name=name,
            additional_kwargs={"execution_record": record.to_dict()},
        ),
    ]


def test_prune_read_superseded_by_later_read():
    """Assert an earlier read of one file yields to a later read"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=1, limit=50, body="b" * 3000))
    messages.append(HumanMessage(content="q3"))

    result, stats = prune_messages(messages, age_eviction=False)

    assert stats["pruned_blocks"] == 2
    assert result[2].content.startswith("[Tool output")
    assert result[5].content.startswith("[Tool output")
    assert messages[2].content == "a" * 3000


def test_prune_write_invalidates_read():
    """Assert a later write evicts the read of the written file"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=10, body="old body"))
    messages.append(HumanMessage(content="q2"))
    write_record = ToolExecutionRecord(
        call=ToolCall(command="patch", tool_name="patch_file", args={"path": "f.py"}, id="w1"),
        result=ToolResult(
            name="patch_file",
            status="ok",
            output="patched",
            effects=(ResourceEffect(kind="modify", resource="f.py"),),
        ),
        round_index=1,
    )
    messages.append(
        AIMessage(
            content="", tool_calls=[{"id": "w1", "name": "patch_file", "args": {"path": "f.py"}}]
        )
    )
    messages.append(
        ToolMessage(
            content="patched",
            tool_call_id="w1",
            name="patch_file",
            additional_kwargs={"execution_record": write_record.to_dict()},
        )
    )
    messages.append(HumanMessage(content="q3"))

    result, stats = prune_messages(messages, age_eviction=False)

    assert stats["pruned_blocks"] == 1
    assert "outdated" in result[2].content
    assert result[5].content == "patched"


def test_prune_dedups_nested_read_range():
    """Assert a nested re-read of an unchanged file evicts as a range duplicate"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=10, limit=5, body="b" * 3000))
    messages.append(HumanMessage(content="q3"))

    result, stats = prune_messages(messages, age_eviction=False, enable_range_dedup=True)

    assert stats["pruned_blocks"] == 1
    assert result[2].content == "a" * 3000
    assert "omitted to save tokens" in result[5].content


def test_prune_keeps_partially_overlapping_read():
    """Assert a partially overlapping re-read stays in full"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=30, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=40, limit=20, body="b" * 3000))
    messages.append(HumanMessage(content="q3"))

    result, _stats = prune_messages(messages, age_eviction=False, enable_range_dedup=True)

    assert result[5].content == "b" * 3000


def test_prune_does_not_mutate_input_history():
    """Assert pruning returns a new list and leaves the input history untouched"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=1, limit=50, body="b" * 3000))
    original_body = messages[2].content

    prune_messages(messages, age_eviction=False)

    assert messages[2].content == original_body
    assert isinstance(messages[2], ToolMessage)


def test_prune_message_count_preserved():
    """Assert pruning replaces messages without changing their count"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=1, limit=50, body="b" * 3000))

    result, _stats = prune_messages(messages, age_eviction=False)

    assert len(result) == len(messages)


def test_prune_below_compaction_threshold_keeps_outputs():
    """Assert a small context keeps old tool outputs verbatim"""
    messages = [HumanMessage(content="q1")]
    messages.extend(
        _generic_call(call_id="t1", name="shell", content="$ cmd\n" + "z" * 5000, round_index=0)
    )
    messages.append(HumanMessage(content="q2"))

    result, stats = prune_messages(messages, age_eviction=True, keep_recent_rounds=1)

    assert stats["pruned_blocks"] == 0
    assert result[2].content == "$ cmd\n" + "z" * 5000


def test_prune_stale_read_evicted_above_threshold():
    """Assert a large old read collapses once compaction is enabled"""
    messages = [HumanMessage(content="q1")]
    messages.extend(
        _generic_call(call_id="t1", name="shell", content="$ cmd\n" + "z" * 400_000, round_index=0)
    )
    messages.append(HumanMessage(content="q2"))
    messages.append(HumanMessage(content="q3"))

    result, stats = prune_messages(
        messages, age_eviction=True, keep_recent_rounds=1, min_context_tokens=100_000
    )

    assert stats["pruned_blocks"] == 1
    assert result[2].content.startswith("[Tool output")
    assert messages[2].content.startswith("$ cmd")


def test_prune_folds_old_tool_output_into_marker():
    """Assert folding replaces an old heavy output with a marker"""
    messages = [HumanMessage(content="q1")]
    messages.extend(
        _generic_call(
            call_id="t1", name="web_search", content="results " + "x" * 6000, round_index=0
        )
    )
    messages.append(HumanMessage(content="q2"))

    result, stats = prune_messages(
        messages, age_eviction=False, tool_fold_rounds=1, keep_recent_rounds=1
    )

    assert set(stats["features"]) == {"tool_folding"}
    assert stats["features"]["tool_folding"]["blocks"] == 1
    assert stats["features"]["tool_folding"]["saved_chars"] > 0
    assert result[2].content.startswith("[Tool output omitted to save tokens")


def test_prune_preserves_old_and_new_skill_instructions():
    """Keep skill instructions from current and previously saved execution records"""
    assert TOOL.descriptor.policy.context_retention == ContextRetention.PERSISTENT
    messages = [HumanMessage(content="q1")]

    for retention in (ContextRetention.EPHEMERAL, TOOL.descriptor.policy.context_retention):
        messages.extend(
            _generic_call(
                call_id=retention.value,
                name="skill",
                content=f"Instructions for {retention.value} " + "x" * 400,
                round_index=0,
                retention=retention.value,
            )
        )

    messages.extend(HumanMessage(content=f"q{number}") for number in range(2, 30))
    result, stats = prune_messages(
        messages, age_eviction=True, tool_fold_rounds=1, keep_recent_rounds=1, min_context_tokens=1
    )

    assert stats["pruned_blocks"] == 0
    assert result[2].content == messages[2].content
    assert result[4].content == messages[4].content


def test_prune_preserves_skill_instructions_without_persistent_retention():
    """Keep skill outputs with missing or normal execution metadata"""
    messages = [HumanMessage(content="q1")]
    messages.extend(
        _generic_call(
            call_id="recorded", name="skill", content="Recorded instructions " + "x" * 4000,
            round_index=0,
        )
    )
    messages.extend(
        [
            AIMessage(content="", tool_calls=[{"id": "unrecorded", "name": "skill", "args": {}}]),
            ToolMessage(
                content="Unrecorded instructions " + "y" * 4000,
                tool_call_id="unrecorded", name="skill",
            ),
        ]
    )
    messages.extend(HumanMessage(content=f"q{number}") for number in range(2, 30))

    result, stats = prune_messages(
        messages=messages, age_eviction=True, tool_fold_rounds=1,
        keep_recent_rounds=1, min_context_tokens=1,
    )

    assert stats["pruned_blocks"] == 0
    assert result[2].content == messages[2].content
    assert result[4].content == messages[4].content


def test_prune_summarizes_runtime_tool_results_beyond_keep_window():
    """Assert old synthetic runtime result blocks collapse to summaries"""

    def _synthetic_round(index: int) -> HumanMessage:
        """Build one synthetic runtime tool results message"""
        blocks = (
            f'<result tool="shell" command="cmd{index}" exit_code="0">out</result>'
            f'<result tool="shell" command="cmd{index}" exit_code="1">err</result>'
        )
        return HumanMessage(
            content=f'<runtime_tool_results count="2">{blocks}</runtime_tool_results>',
            additional_kwargs={"synthetic": True},
        )

    messages = []
    for index in range(4):
        messages.append(_synthetic_round(index))
        messages.append(HumanMessage(content=f"question {index}"))

    result, stats = prune_messages(messages, age_eviction=True, min_context_tokens=1)

    assert stats["pruned_blocks"] == 1
    assert result[0].content.startswith("<runtime_tool_results_summary")
    assert result[-2].content.startswith("<runtime_tool_results count")


def test_prune_keeps_runtime_tool_results_within_keep_window():
    """Assert a single round keeps its runtime result block untouched"""
    blocks = '<result tool="shell" command="cmd" exit_code="0">out</result>'
    messages = [
        HumanMessage(
            content=f'<runtime_tool_results count="1">{blocks}</runtime_tool_results>',
            additional_kwargs={"synthetic": True},
        ),
        HumanMessage(content="question"),
    ]

    result, stats = prune_messages(messages, age_eviction=True, min_context_tokens=1)

    assert stats["pruned_blocks"] == 0
    assert result[0].content.startswith("<runtime_tool_results count")


def test_prune_reports_file_dedup_feature_stats():
    """Assert pruning statistics report pruned blocks, saved chars and feature attribution"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="a" * 3000))
    messages.append(HumanMessage(content="q2"))
    messages.extend(_read_call(call_id="r2", path="f.py", offset=1, limit=50, body="b" * 3000))

    _result, stats = prune_messages(messages, age_eviction=False)

    assert stats["pruned_blocks"] == 2
    assert stats["saved_chars"] > 0
    assert stats["features"]["file_dedup"]["blocks"] == 2


def test_prune_empty_history():
    """Assert pruning an empty history returns no statistics"""
    result, stats = prune_messages([])

    assert result == []
    assert stats == {"pruned_blocks": 0, "saved_chars": 0, "features": {}}


def test_prune_returns_single_round_history_unchanged():
    """Assert a single-round history passes through pruning verbatim"""
    messages = [HumanMessage(content="q1")]
    messages.extend(_read_call(call_id="r1", path="f.py", offset=1, limit=50, body="fresh body"))

    result, stats = prune_messages(messages, age_eviction=False)

    assert stats["pruned_blocks"] == 0
    assert result[2].content == "fresh body"


def test_unbounded_read_covers_later_nested_range():
    """Use an unbounded effect as coverage without guessing the file length"""
    messages = [HumanMessage(content="first")]
    messages.extend(_read_call(call_id="whole", path="f.py", offset=1, limit=50, body="whole file"))
    messages[2].additional_kwargs["execution_record"]["result"]["effects"][0]["end"] = None
    messages.append(HumanMessage(content="second"))
    messages.extend(_read_call(call_id="nested", path="f.py", offset=500, limit=5, body="nested"))
    messages.append(HumanMessage(content="third"))
    result, stats = prune_messages(messages=messages, age_eviction=False)
    assert result[2].content == "whole file"
    assert "omitted to save tokens" in result[5].content
    assert stats["pruned_blocks"] == 1


def test_failed_partial_write_invalidates_previous_read():
    """Invalidate stale reads for actual writes even when the tool result failed"""
    messages = [HumanMessage(content="first")]
    messages.extend(_read_call(call_id="read", path="f.py", offset=1, limit=5, body="old"))
    messages.append(HumanMessage(content="second"))
    record = ToolExecutionRecord(
        call=ToolCall(command="patch", tool_name="patch_file", id="write"),
        result=ToolResult(
            name="patch_file",
            status="error",
            output="partial failure",
            effects=(ResourceEffect(kind="modify", resource="f.py"),),
        ),
        round_index=2,
    )
    messages.append(
        ToolMessage(
            content="partial failure",
            tool_call_id="write",
            name="patch_file",
            additional_kwargs={"execution_record": record.to_dict()},
        )
    )
    messages.append(HumanMessage(content="third"))
    result, _stats = prune_messages(messages=messages, age_eviction=False)
    assert "outdated" in result[2].content
    assert result[4].content == "partial failure"


def test_prune_keeps_retained_outputs_and_evicts_legacy_output():
    """Preserve retained records while evicting old legacy results"""
    messages = [HumanMessage(content="first")]
    messages.extend(
        _generic_call(
            call_id="persistent",
            name="custom",
            content="persistent data",
            round_index=1,
            retention="persistent",
        )
    )
    messages.extend(
        _generic_call(
            call_id="ephemeral",
            name="custom",
            content="ephemeral data",
            round_index=1,
            retention="ephemeral",
        )
    )
    messages[4].additional_kwargs["execution_record"]["result"]["effects"] = [
        {"kind": "read", "resource": "instructions", "start": None, "end": None, "metadata": {}}
    ]
    messages.append(
        ToolMessage(content="legacy output" * 500, tool_call_id="legacy", name="unknown")
    )
    messages.extend(HumanMessage(content=f"next {index}") for index in range(12))
    result, stats = prune_messages(messages=messages, min_context_tokens=0, keep_recent_rounds=1)
    assert result[2].content == "persistent data"
    assert result[4].content == "ephemeral data"
    assert "omitted" in result[5].content
    assert stats["pruned_blocks"] == 1
