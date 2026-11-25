import asyncio
from unittest.mock import Mock

import pytest

from necli.application.agent.subagent_api import _ApiSubagentRunner, run_api_subagents
from necli.application.agent.subagents.contracts import validate_final_answer
from necli.application.agent.subagents.format import expand_scout_ranges, format_subagent_results
from necli.application.agent.subagents.scheduler import SubagentScheduler
from necli.core.models.subagents import SubagentTask
from necli.core.models.tools import ToolCall
from necli.infrastructure.subagents.progress import ProgressRepository
from necli.infrastructure.tools.files.read import read
from tests.agent.subagents.helpers import collaborators, control


class SourceExecutor:
    """Execute the actual file reader against the supplied worker workspace"""

    async def execute(self, *, call, working_directory):
        """Resolve the reference in the worker workspace and invoke the file reader"""
        return read(call=ToolCall(
            command=call.command, tool_name="read",
            args={**call.args, "path": str(working_directory / call.args["path"])},
        ))


@pytest.mark.parametrize("heading", ["CODE", "## CODE", "**CODE:**"])
def test_source_ranges_use_real_reader(tmp_path, heading):
    """Expand only CODE entries with inclusive bounds and original indentation"""
    (tmp_path / "session.py").write_text(
        "import os\nclass Session:\n    def __init__(self):\n        pass\nend\n",
        encoding="utf-8",
    )
    expanded = asyncio.run(expand_scout_ranges(
        text=f"FINDINGS\nsession.py - 2:4\n{heading}\nsession.py - 2:4\nsession.py - 1:1\nIMPORTS\nsession.py - 2:4",
        executor=SourceExecutor(), working_directory=tmp_path,
    ))
    assert expanded == (
        f"FINDINGS\nsession.py - 2:4\n{heading}\nsession.py - 2:4\n```\nclass Session:\n"
        "    def __init__(self):\n        pass\n```\nsession.py - 1:1\n```\nimport os\n```"
        "\nIMPORTS\nsession.py - 2:4"
    )


@pytest.mark.parametrize("reference", [
    "session.py: 2-4", "session.py - lines 2:4", "- `session.py` - 2:4 explanation",
    "session.py — 2–4", "session.py - 2:4 explanation", "session.py - 0:4",
    "session.py - 4:2", "description only",
])
def test_code_rejects_non_contract_entries(reference):
    """Reject prose, legacy formats and invalid bounds in the CODE section"""
    errors = validate_final_answer(
        answer=f"FINDINGS\nsummary\nCODE\n{reference}\nIMPORTS\nnone", role="scout", code=True,
    )
    assert len(errors) == 1
    assert "CODE requires path - N:M" in errors[0]


def test_source_read_errors_are_explicit(tmp_path):
    """Report unavailable files without inventing source content"""
    expanded = asyncio.run(expand_scout_ranges(
        text="FINDINGS\nsummary\nCODE\nmissing.py - 1:2\nIMPORTS\nnone",
        executor=SourceExecutor(), working_directory=tmp_path,
    ))
    assert "source unavailable: File not found:" in expanded


@pytest.mark.parametrize("code", [False, True])
def test_scout_source_is_saved_and_delivered_to_main_and_dependents(tmp_path, monkeypatch, code):
    """Run real worker waves and persistence with scripted model replies and actual source reads"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "session.py").write_text("class Session:\n    pass\n", encoding="utf-8")
    store = ProgressRepository(run_directory=tmp_path / "run")
    store.initialize(total=2)
    received = []
    reads = []

    class RecordingExecutor(SourceExecutor):
        """Record actual source reads triggered by report expansion"""

        async def execute(self, *, call, working_directory):
            """Capture the request before invoking the real reader"""
            reads.append(call)
            return await super().execute(call=call, working_directory=working_directory)

    async def model(worker):
        """Supply role-compliant replies and capture the successor's actual context"""
        if worker.role == "scout":
            assert worker.index == 0
            assert worker.code is code
            return "FINDINGS\nSession located\nCODE\nsession.py - 1:2\nIMPORTS\nnone", []

        received.append(worker.dep_context)
        return "IMPLEMENTATION\ndone\nCHANGED\nnone\nVERIFICATION\ninspection", []

    monkeypatch.setattr(_ApiSubagentRunner, "_call_model", model)
    services = collaborators()
    services["executor_factory"] = lambda **kwargs: RecordingExecutor()
    tasks = [
        SubagentTask(role="scout", prompt="inspect", code=code),
        SubagentTask(role="implement", prompt="consume report", depends_on=[1]),
    ]
    results = asyncio.run(run_api_subagents(
        tasks=tasks, proof="test", default_provider_id="p", default_model_id="m",
        event_sink=Mock(), run_id="source", controls=[control(), control()],
        max_concurrency=1, leases=[None, None], project_root=str(workspace),
        provisioner=Mock(), preset_service=Mock(load=Mock(return_value=None)), scheduler=SubagentScheduler(),
        store=store, **services,
    ))
    if code:
        expected = "session.py - 1:2\n```\nclass Session:\n    pass\n```"
        assert len(reads) == 1
    else:
        expected = "FINDINGS\nSession located\nCODE\nsession.py - 1:2\nIMPORTS\nnone"
        assert len(reads) == 0

    assert all(result.status == "ok" for result in results)
    assert expected in results[0].response
    assert expected in received[0]
    assert expected in format_subagent_results(results=results, tasks=tasks)
    assert expected in (store.run_directory / "results" / "1.md").read_text(encoding="utf-8")
