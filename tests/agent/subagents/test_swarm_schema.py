"""Swarm subagent schema validation and request normalization."""
from types import SimpleNamespace

from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.core.models.mode import AgentMode
from necli.infrastructure.tools.catalog import RegistryToolCatalog
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.runtime.catalog import ToolRegistry
from necli.infrastructure.tools.subagent import TOOL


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
