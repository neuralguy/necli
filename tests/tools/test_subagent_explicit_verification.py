from dataclasses import replace

import pytest

from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.subagent import TOOL, subagent_mode_schema


@pytest.mark.parametrize("mode", ["agent", "swarm"])
def test_verifier_schema_accepts_explicit_role(mode):
    """Validate and construct explicitly requested verification workers"""
    task = {"label": "review", "prompt": "check the change", "role": "verify"}
    args = task

    if mode == "swarm":
        args = {"phases": [{"tasks": [task]}]}

    descriptor = replace(TOOL.descriptor, input_schema=subagent_mode_schema(mode=mode))
    normalized, error = validate_and_normalize(tool_name="subagent", args=args, descriptor=descriptor)
    assert error is None
    tasks, _ = build_subagent_task_specs(args=normalized, mode=mode)
    assert tasks[0].role == "verify"
    assert tasks[0].model == "default"
    assert tasks[0].provider == "default"
