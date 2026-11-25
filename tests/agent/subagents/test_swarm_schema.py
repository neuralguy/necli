"""Swarm subagent schema validation and request normalization."""
import json
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.core.models.mode import AgentMode
from necli.core.models.tools import ToolCall, ToolResult
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.executor import RegistryToolExecutor
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.subagent import TOOL
from necli.resources.prompts import base


def _validated_args(*, start_from=None, isolate=False, expect_error=False):
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    catalog = RegistryToolCatalog(
        registry=registry,
        settings=SimpleNamespace(get=lambda *, key, default=None: default),
    )
    schema = next(item for item in catalog.descriptors(mode=AgentMode.SWARM) if item.name == "subagent")
    args = {"phases": [{"tasks": [{"label": "inspect", "prompt": "Find files", "role": "scout"}]}], "isolate": isolate}
    if start_from is not None:
        args["start_from"] = start_from
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=schema)
    if expect_error:
        assert error is not None
        return error

    assert error is None, error
    return normalized


def test_non_isolated_swarm_keeps_start_from_unset():
    args = _validated_args()
    assert "start_from" not in args
    tasks, _ = build_subagent_task_specs(args, mode="swarm")
    assert len(tasks) == 1 and tasks[0].role == "scout"


def test_explicit_start_from_requires_isolation():
    assert _validated_args(start_from="latest", expect_error=True) is not None


def test_isolated_swarm_rejects_unknown_start_from():
    assert _validated_args(start_from="unknown", isolate=True, expect_error=True) is not None


def test_isolated_swarm_accepts_explicit_start_from():
    args = _validated_args(start_from="working", isolate=True)
    tasks, _ = build_subagent_task_specs(args, mode="swarm")
    assert len(tasks) == 1


@pytest.mark.parametrize(argnames="placeholder", argvalues=[None, "null"])
@pytest.mark.parametrize(argnames="isolate", argvalues=[False, True])
def test_start_from_null_placeholders_are_omitted(placeholder, isolate):
    """Normalize optional checkpoint placeholders without changing isolation"""
    normalized, error = validate_and_normalize(
        tool_name="subagent",
        args={"phases": [{"tasks": [{"label": "inspect", "prompt": "Inspect", "role": "scout"}]}],
              "start_from": placeholder, "isolate": isolate},
        descriptor=TOOL.descriptor,
    )
    assert error is None
    assert "start_from" not in normalized
    assert normalized["isolate"] is isolate


@pytest.mark.parametrize(argnames="start_from", argvalues=["latest", "working"])
@pytest.mark.parametrize(argnames="isolate", argvalues=[False, True])
def test_checkpoint_selection_keeps_isolation_requirement(start_from, isolate):
    """Accept explicit checkpoint selection only for isolated runs"""
    if isolate:
        args = _validated_args(start_from=start_from, isolate=isolate)
        assert args["start_from"] == start_from
    else:
        error = _validated_args(start_from=start_from, isolate=isolate, expect_error=True)
        assert error == (
            "Invalid arguments for subagent at $.isolate: True was expected Description: "
            "Use Git worktrees instead of the shared working directory. An explicit start_from "
            "requires isolate=true. Otherwise omit start_from"
        )


@pytest.mark.parametrize(argnames="mode", argvalues=[AgentMode.AGENT, AgentMode.SWARM])
def test_missing_task_label_explains_required_name(mode):
    """Describe the missing per-task label in both public modes"""
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    catalog = RegistryToolCatalog(
        registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default),
    )
    descriptor = next(item for item in catalog.descriptors(mode=mode) if item.name == "subagent")
    args = {"prompt": "Inspect", "role": "scout"}
    path = "$"

    if mode == AgentMode.SWARM:
        args = {"phases": [{"tasks": [args]}]}
        path = "$.phases[0].tasks[0]"

    _, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=descriptor)
    assert error == (
        f"Invalid arguments for subagent at {path}: 'label' is a required property "
        "Description: Required short name for this task, not the whole run"
    )


@pytest.mark.parametrize(argnames="count", argvalues=[3, 4])
@pytest.mark.parametrize(argnames="brief", argvalues=[None, "Shared contracts"])
def test_shared_brief_requirement_at_four_tasks(count, brief):
    """Require shared context at the phase-size boundary"""
    _, error = validate_and_normalize(
        tool_name="subagent", descriptor=TOOL.descriptor,
        args={"phases": [{"brief": brief, "tasks": [
            {"label": f"inspect {index}", "prompt": "Inspect", "role": "scout"}
            for index in range(count)
        ]}]},
    )

    if count == 4 and brief is None:
        assert error == (
            "Invalid arguments for subagent at $.phases[0]: 'brief' is a required property "
            "Description: Shared phase context, required for four or more tasks. Include Goal, "
            "Shared contracts and numbered Tasks covering ownership, objective, acceptance and dependencies"
        )
    else:
        assert error is None


@pytest.mark.parametrize(
    argnames=("dependency", "expected"),
    argvalues=[
        (1, ("task 2 (phase 1): dependency 1 (phase 1) must belong to an earlier phase. "
             "Move the dependent task to a later phase. depends_on uses global 1-based task indices")),
        (2, ("task 2 (phase 1): dependency 2 (phase 1) must belong to an earlier phase. "
             "Move the dependent task to a later phase. depends_on uses global 1-based task indices")),
        (3, ("task 2 (phase 1): dependency 3 (phase 2) must belong to an earlier phase. "
             "Move the dependent task to a later phase. depends_on uses global 1-based task indices")),
        (4, "task 2: depends_on references missing task 4"),
    ],
)
def test_invalid_dependencies_identify_task_and_phase(dependency, expected):
    """Reject same-phase, self, future and missing references without reordering"""
    args = {"phases": [
        {"tasks": [
            {"label": "first", "prompt": "Inspect", "role": "scout"},
            {"label": "second", "prompt": "Inspect", "role": "scout", "depends_on": [dependency]},
        ]},
        {"tasks": [{"label": "third", "prompt": "Inspect", "role": "scout"}]},
    ]}
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=TOOL.descriptor)
    assert error is None

    with pytest.raises(ValueError) as caught:
        build_subagent_task_specs(args=normalized, mode="swarm")

    assert str(caught.value) == expected


@pytest.mark.parametrize(
    argnames=("mode", "guide"),
    argvalues=[("agent", base.SUBAGENTS_AGENT), ("swarm", base.SUBAGENTS_SWARM)],
)
def test_prompt_examples_follow_effective_contract(mode, guide):
    """Validate published delegation examples and their runtime task specifications"""
    args = next(json.loads(s=line) for line in guide.splitlines() if line.startswith("{"))
    registry = ToolRegistry()
    registry.register(tool=TOOL)
    catalog = RegistryToolCatalog(
        registry=registry, settings=SimpleNamespace(get=lambda *, key, default=None: default),
    )
    descriptor = next(item for item in catalog.descriptors(mode=AgentMode(mode)) if item.name == "subagent")
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=descriptor)
    assert error is None
    tasks, _ = build_subagent_task_specs(args=normalized, mode=mode)

    if mode == "swarm":
        assert [task.depends_on for task in tasks] == [[], [1]]
        assert [task.phase_index for task in tasks] == [1, 2]
    else:
        assert tasks[0].role == "scout"
        assert tasks[0].label == "inspect parser"


@pytest.mark.asyncio
@pytest.mark.parametrize(argnames="start_from", argvalues=["null", "working"])
async def test_executor_normalizes_before_dispatch_and_blocks_invalid_calls(tmp_path, start_from):
    """Exercise the effective catalog and executor boundary before handler dispatch"""
    registry = ToolRegistry()
    handler = Mock(return_value=ToolResult(name="subagent", status="ok", output="delegated"))
    registry.register(tool=replace(TOOL, handler=handler))
    settings = SimpleNamespace(get=lambda *, key, default=None: default)
    catalog = RegistryToolCatalog(registry=registry, settings=settings)
    executor = RegistryToolExecutor(
        registry=registry, catalog=catalog, settings=settings,
        permission_policy=Mock(), event_sink=Mock(), hooks=SimpleNamespace(run=Mock(return_value={})),
        diagnostics=Mock(), cancellation_factory=Mock(), mode=AgentMode.SWARM,
        handler_context=lambda **kwargs: nullcontext(), bind_cancellation=Mock(),
    )
    call = ToolCall(tool_name="subagent", command="delegate", args={
        "start_from": start_from, "isolate": False,
        "phases": [{"tasks": [{"label": "inspect", "prompt": "Inspect", "role": "scout"}]}],
    })
    result = await executor.execute(call=call, working_directory=tmp_path)

    if start_from == "null":
        assert result.status == "ok"
        assert result.output == "delegated"
        assert "start_from" not in call.args
        assert call.args["isolate"] is False
        handler.assert_called_once()
    else:
        assert result.status == "error"
        handler.assert_not_called()
