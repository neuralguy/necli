from __future__ import annotations

import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from necli.application.agent.context import AgentContext
from necli.bootstrap.planning import create_plan_service
from necli.core.models.agent_events import PlanUpdated
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.plan import TOOL, PlanTool
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize


class RecordingSink:
    """Collect agent events published during one plan run"""

    def __init__(self) -> None:
        """Start with an empty event list"""
        self.events = []

    def emit(self, event) -> None:
        """Append one published event"""
        self.events.append(event)


def execute_call(*, call, tool=TOOL):
    """Validate the registered schema before invoking an explicitly bound handler"""
    normalized, error = validate_and_normalize(
        tool_name=call.tool_name, args=call.args, descriptor=tool.descriptor
    )

    if error:
        return ToolResult(
            name=call.tool_name, status="error", output=error, exit_code=1, command=call.command
        )

    call.args = normalized
    return tool.handler(call=call)


@pytest.fixture
def isolated_context(tmp_path, monkeypatch):
    """Provide one silent agent context bound to a temporary repository location"""
    context = AgentContext(
        working_dir=str(tmp_path),
        silent_console=True,
        plan_service=create_plan_service(directory=tmp_path),
    )
    tool = replace(
        TOOL,
        handler=PlanTool(service=context.plan_service, event_sink=context.event_handler).execute,
    )
    monkeypatch.setattr(
        target=sys.modules[__name__], name="execute_call", value=partial(execute_call, tool=tool)
    )
    return context


@pytest.fixture
def recording_context(tmp_path, monkeypatch):
    """Provide one silent agent context with a recording event sink"""
    sink = RecordingSink()
    context = AgentContext(
        working_dir=str(tmp_path),
        silent_console=True,
        event_handler=sink,
        plan_service=create_plan_service(directory=tmp_path),
    )
    tool = replace(TOOL, handler=PlanTool(service=context.plan_service, event_sink=sink).execute)
    monkeypatch.setattr(
        target=sys.modules[__name__], name="execute_call", value=partial(execute_call, tool=tool)
    )
    return context, sink


def _create_call() -> ToolCall:
    """Build one schema-valid plan create call"""
    return ToolCall(
        command="plan",
        tool_name="plan",
        args={
            "action": "create",
            "goal": "demo goal",
            "steps": [{"title": "a"}, {"title": "b"}, {"title": "c"}],
        },
    )


@pytest.mark.parametrize(
    "args,message",
    [
        ({"action": "update", "updates": []}, "Plan update did not resolve a step"),
        ({"action": "update", "index": 1, "updates": []}, "Plan update did not resolve a step"),
        (
            {"action": "update", "index": 1, "status": "done", "updates": []},
            "Plan update did not resolve a step",
        ),
        (
            {
                "action": "update",
                "updates": [{"index": 1, "status": "done"}, {"index": 99, "status": "done"}],
            },
            "Plan update did not resolve a step",
        ),
    ],
)
def test_schema_valid_update_boundaries(recording_context, tmp_path, args, message):
    """Exercise schema-valid failures without mutation, persistence or events"""
    context, sink = recording_context
    execute_call(call=_create_call())
    before = (tmp_path / ".plan.md").read_text(encoding="utf-8")
    statuses = [step.status for step in context.plan.steps]
    result = execute_call(call=ToolCall(command="plan", tool_name="plan", args=args))
    assert result.status == "error"
    assert result.output == message
    assert [step.status for step in context.plan.steps] == statuses
    assert (tmp_path / ".plan.md").read_text(encoding="utf-8") == before
    assert len(sink.events) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"title": "b"},
        {"index": 99, "status": "skipped"},
        {"index": [2, 3], "title": "c", "status": "skipped"},
    ],
)
def test_batch_updates_override_top_level_fields(recording_context, tmp_path, fields):
    """Ignore top-level selectors and status when a batch is supplied"""
    context, sink = recording_context
    execute_call(call=_create_call())
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={
                "action": "update",
                **fields,
                "updates": [{"index": 1, "status": "done"}],
            },
        )
    )
    assert result.status == "ok"
    assert [step.status.value for step in context.plan.steps] == ["done", "in_progress", "pending"]
    assert sink.events[-1].focus_index == 0
    assert len(sink.events) == 2
    restored = create_plan_service(directory=tmp_path).load()
    assert [step.status for step in restored.steps] == [step.status for step in context.plan.steps]


def test_whitespace_title_uses_current_step(recording_context):
    """Exercise whitespace title selection after progress advances"""
    context, sink = recording_context
    execute_call(call=_create_call())
    execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "index": 1, "status": "done"},
        )
    )
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "title": "   ", "status": "done"},
        )
    )
    assert result.status == "ok"
    assert context.plan.steps[1].status.value == "done"
    assert sink.events[-1].focus_index == 1


def test_plan_without_context_returns_error():
    """Assert plan commands without an active agent context fail"""
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "updates": [{"index": 1, "status": "done"}]},
        )
    )

    assert result.status == "error"
    assert result.exit_code == 1
    assert "run-owned plan service" in result.output


def test_plan_create_updates_context_and_file(isolated_context, tmp_path):
    """Assert plan creation updates the context plan and persists the file"""
    result = execute_call(call=_create_call())

    assert result.status == "ok"
    assert [step.title for step in isolated_context.plan.steps] == ["a", "b", "c"]
    assert (tmp_path / ".plan.md").exists()


def test_plan_create_dispatches_plan_update_event(recording_context):
    """Assert plan creation dispatches a PlanUpdated event to the sink"""
    _context, sink = recording_context

    result = execute_call(call=_create_call())

    assert result.status == "ok"
    assert len(sink.events) == 1
    assert isinstance(sink.events[0], PlanUpdated)
    assert sink.events[0].action == "create"
    assert sink.events[0].focus_index == 0


def test_plan_update_marks_step_done(recording_context):
    """Assert plan updates mark steps done and dispatch their events"""
    context, sink = recording_context
    execute_call(call=_create_call())

    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "index": 1, "status": "done"},
        )
    )

    assert result.status == "ok"
    assert context.plan.steps[0].status.value == "done"
    assert sink.events[-1].action == "update"


def test_plan_batch_update_resolves_all_steps(recording_context):
    """Assert batch updates resolve every listed step"""
    context, sink = recording_context
    execute_call(call=_create_call())

    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={
                "action": "update",
                "updates": [
                    {"index": 1, "status": "done"},
                    {"index": 2, "status": "done"},
                ],
            },
        )
    )

    assert result.status == "ok"
    assert sink.events[-1].focus_index == 1

    statuses = [step.status.value for step in context.plan.steps]

    assert statuses[0] == "done"
    assert statuses[1] == "done"


@pytest.mark.parametrize(
    "fields,titles,statuses,focus",
    [
        ({}, ["a", "b", "c", "d"], ["in_progress", "pending", "pending", "pending"], 3),
        (
            {"index": 2, "status": "in_progress"},
            ["a", "d", "b", "c"],
            ["pending", "in_progress", "pending", "pending"],
            1,
        ),
    ],
)
def test_plan_add_step_persists_and_emits_event(recording_context, tmp_path, fields, titles, statuses, focus):
    """Add steps through schema validation and persist their ordering and progress"""
    context, sink = recording_context
    execute_call(call=_create_call())
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "add_step", "title": "d", **fields},
        )
    )

    assert result.status == "ok"
    assert [step.title for step in context.plan.steps] == titles
    assert [step.status.value for step in context.plan.steps] == statuses
    assert len(sink.events) == 2
    assert sink.events[-1].action == "add_step"
    assert sink.events[-1].focus_index == focus
    restored = create_plan_service(directory=tmp_path).load()
    assert [step.to_dict() for step in restored.steps] == [step.to_dict() for step in context.plan.steps]


@pytest.mark.parametrize(
    "index,titles,statuses",
    [
        (3, ["a", "b"], ["in_progress", "pending"]),
        (1, ["b", "c"], ["in_progress", "pending"]),
    ],
)
def test_plan_remove_step_persists_and_emits_event(recording_context, tmp_path, index, titles, statuses):
    """Remove steps through schema validation and persist the remaining active step"""
    context, sink = recording_context
    execute_call(call=_create_call())
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "remove_step", "index": index},
        )
    )

    assert result.status == "ok"
    assert [step.title for step in context.plan.steps] == titles
    assert [step.status.value for step in context.plan.steps] == statuses
    assert len(sink.events) == 2
    assert sink.events[-1].action == "remove_step"
    assert sink.events[-1].focus_index == index - 1
    restored = create_plan_service(directory=tmp_path).load()
    assert [step.to_dict() for step in restored.steps] == [step.to_dict() for step in context.plan.steps]


@pytest.mark.parametrize(
    "args",
    [
        {"action": "add_step"},
        {"action": "add_step", "title": "d", "index": [1]},
        {"action": "add_step", "title": "d", "index": 0},
        {"action": "add_step", "title": "d", "unknown": True},
        {"action": "remove_step"},
        {"action": "remove_step", "index": [1]},
        {"action": "remove_step", "index": 0},
        {"action": "remove_step", "index": 1, "unknown": True},
    ],
)
def test_plan_step_edits_reject_invalid_arguments_without_mutation(recording_context, tmp_path, args):
    """Reject malformed step edits before changing state, persistence or events"""
    context, sink = recording_context
    execute_call(call=_create_call())
    before_steps = [step.to_dict() for step in context.plan.steps]
    before_file = (tmp_path / ".plan.md").read_text(encoding="utf-8")
    result = execute_call(call=ToolCall(command="plan", tool_name="plan", args=args))

    assert result.status == "error"
    assert result.output.startswith("Invalid arguments for plan at $")
    assert [step.to_dict() for step in context.plan.steps] == before_steps
    assert (tmp_path / ".plan.md").read_text(encoding="utf-8") == before_file
    assert len(sink.events) == 1


def test_plan_complete_deletes_file(recording_context):
    """Assert completing every step removes the persisted plan file"""
    context, _sink = recording_context
    execute_call(call=_create_call())
    plan_file = f"{context.effective_plan_dir}/.plan.md"

    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={
                "action": "update",
                "updates": [
                    {"index": 1, "status": "done"},
                    {"index": 2, "status": "done"},
                    {"index": 3, "status": "done"},
                ],
            },
        )
    )

    assert result.status == "ok"
    assert not Path(plan_file).exists()
    assert context.plan.is_complete


def test_plan_dir_overrides_working_dir(tmp_path):
    """Assert plan persistence follows the context plan directory"""
    plan_dir = tmp_path / "plans"
    context = AgentContext(
        working_dir=str(tmp_path),
        silent_console=True,
        plan_dir=str(plan_dir),
        plan_service=create_plan_service(directory=plan_dir),
    )
    tool = replace(
        TOOL,
        handler=PlanTool(service=context.plan_service, event_sink=context.event_handler).execute,
    )
    result = execute_call(call=_create_call(), tool=tool)

    assert result.status == "ok"
    assert (plan_dir / ".plan.md").exists()
    assert not (tmp_path / ".plan.md").exists()


def test_plan_invalid_action_fails_at_validation(isolated_context):
    """Assert an unknown action fails schema validation before the planner"""
    result = execute_call(call=ToolCall(command="plan", tool_name="plan", args={"action": "bogus"}))

    assert result.status == "error"
    assert "Invalid arguments for plan" in result.output


def test_plan_without_active_plan_reports_error(isolated_context):
    """Assert updates without a plan report the no-active-plan error"""
    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "index": 1, "status": "done"},
        )
    )

    assert result.status == "error"
    assert result.exit_code == 1
    assert "No active plan exists" in result.output


def test_plan_unresolvable_update_reports_error(recording_context):
    """Assert an out-of-range update target reports the planner error"""
    _context, _sink = recording_context
    execute_call(call=_create_call())

    result = execute_call(
        call=ToolCall(
            command="plan",
            tool_name="plan",
            args={"action": "update", "index": 9, "status": "done"},
        )
    )

    assert result.status == "error"
    assert result.exit_code == 1
