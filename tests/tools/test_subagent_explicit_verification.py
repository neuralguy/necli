from necli.application.agent.subagents.specs import build_subagent_task_specs
from necli.infrastructure.tools.runtime.arg_validation import validate_and_normalize
from necli.infrastructure.tools.subagent import TOOL


def test_verifier_schema_accepts_explicit_role():
    """Validate and construct explicitly requested verification workers"""
    task = {"label": "review", "prompt": "check the change", "role": "verify"}
    normalized, error = validate_and_normalize(tool_name="subagent", args=task, descriptor=TOOL.descriptor)
    assert error is None
    tasks, _ = build_subagent_task_specs(args=normalized)
    assert tasks[0].role == "verify"
    assert tasks[0].model == "default"
    assert tasks[0].provider == "default"
