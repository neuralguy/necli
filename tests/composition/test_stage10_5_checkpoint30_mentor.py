import asyncio
from types import SimpleNamespace

import pytest

from necli.application.agent.subagents.control import SubagentControl
from necli.application.diagnostics import NullDiagnosticSink
from necli.bootstrap.mentor import make_mentor_session_factory
from necli.bootstrap.tool_registry import create_builtin_tool_registry
from necli.core.models.streaming import Completed
from necli.core.ports.events import NullEventSink
from necli.interfaces.cli.commands.mentor import Mentor
from necli.interfaces.cli.ui.agent.mentor_view import MentorView


class Settings:
    def get(self, *, key, default=None):
        if key == "mentor_instructions":
            return "Review carefully"
        return default


class Cancellation:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class Gateway:
    def __init__(self):
        self.requests = []

    def open(self, *, selection):
        gateway = self

        class Conversation:
            async def events(self, *, request):
                gateway.requests.append((selection, request))
                yield Completed(message=None, metadata={"text": "VERDICT: PASS\nAll checked"})

        return Conversation()


def compose(tmp_path, *, gateway=None):
    gateway = gateway or Gateway()
    settings = Settings()
    factory = make_mentor_session_factory(
        registry=create_builtin_tool_registry(),
        settings=settings,
        hooks=SimpleNamespace(run=lambda **kwargs: {}),
        diagnostics=NullDiagnosticSink(),
        cancellation_factory=Cancellation,
        background_process_control=SimpleNamespace(),
        model_gateway=gateway,
        prompt_assembler_factory=lambda **kwargs: SimpleNamespace(
            assemble_subagent=lambda **kwargs: "not used by Mentor prompt",
        ),
        prompt_builder=SimpleNamespace(build=lambda **kwargs: "not used by Mentor"),
        scratch_root=tmp_path / "scratch",
    )
    context = SimpleNamespace(
        working_dir=str(tmp_path),
        permission_policy=SimpleNamespace(),
        event_handler=NullEventSink(),
        skills=SimpleNamespace(),
    )
    mentor = Mentor(provider_id="offline", model_id="review-model", model_label="Reviewer")
    session = factory(
        mentor=mentor,
        working_dir=str(tmp_path),
        context=context,
        compress_history=lambda **kw: asyncio.sleep(0, result=("Earlier work summarized", "fake")),
    )
    return session, gateway, factory, context, mentor


def test_production_mentor_executes_model_twice_with_persistent_history(tmp_path):
    session, gateway, _, _, _ = compose(tmp_path)

    async def scenario():
        first = await session.review(
            task="fix imports", assistant_result="done", changed_files="x.py:1-2"
        )
        assert first.verdict == "PASS"
        second = await session.review(
            task="fix tests", assistant_result="done", changed_files="z.py:2-3"
        )
        assert second.verdict == "PASS"

    asyncio.run(scenario())
    assert len(gateway.requests) == 2
    assert gateway.requests[0][0].model_id == "review-model"
    assert gateway.requests[0][1].bill_usage is False
    assert "Review carefully" in gateway.requests[0][1].native_messages[1].content
    assert "[Compressed mentor context]" in gateway.requests[1][1].native_messages[0].content
    assert "Re-verify" in gateway.requests[1][1].native_messages[1].content
    tools = {x["function"]["name"] for x in gateway.requests[0][1].metadata["provider_tools"]}
    assert "read" in tools
    assert "create_file" not in tools
    assert "subagent" not in tools
    assert list((tmp_path / "scratch").glob("*/progress.md"))
    assert session._runner.executor._role == "mentor"


def test_mentor_rebinds_cancel_scope_in_executor_per_review(tmp_path):
    session, _, _, _, _ = compose(tmp_path)
    first = SubagentControl(cancellation_factory=Cancellation)
    second = SubagentControl(cancellation_factory=Cancellation)
    from necli.interfaces.cli.ui.agent.subagent_read_model import SubagentBuffer

    async def scenario():
        await session.review(
            task="a",
            assistant_result="b",
            changed_files="",
            buffer=SubagentBuffer(0, "a", control=first),
        )
        first_executor = session._runner.executor
        await session.review(
            task="c",
            assistant_result="d",
            changed_files="",
            buffer=SubagentBuffer(0, "b", control=second),
        )
        return first_executor

    old_executor = asyncio.run(scenario())
    assert old_executor._delegate.cancellation_factory() is first.cancel_scope
    assert session._runner.executor._delegate.cancellation_factory() is second.cancel_scope
    assert first is not second
    assert not first.cancel_requested


def test_two_mentor_sessions_keep_models_workspaces_and_controls_apart(tmp_path):
    first_dir, second_dir = tmp_path / "first", tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    session_a, gateway_a, *_ = compose(first_dir)
    session_b, gateway_b, *_ = compose(second_dir)
    asyncio.run(session_a.review(task="A", assistant_result="A", changed_files=""))
    asyncio.run(session_b.review(task="B", assistant_result="B", changed_files=""))
    assert session_a._runner is not session_b._runner
    assert session_a._control.cancel_scope is not session_b._control.cancel_scope
    assert len(gateway_a.requests) == len(gateway_b.requests) == 1
    assert str(first_dir) in session_a._runner.proof
    assert str(second_dir) in session_b._runner.proof


def test_mentor_factory_rejects_foreign_working_directory(tmp_path):
    _session, _, factory, context, mentor = compose(tmp_path)
    with pytest.raises(ValueError, match="working directory"):
        factory(
            mentor=mentor,
            working_dir=str(tmp_path / "other"),
            context=context,
            compress_history=lambda **kwargs: asyncio.sleep(0, result=("", "")),
        )


def test_mentor_view_controls_are_bound_to_its_shell(tmp_path):
    recorded = []
    shell = SimpleNamespace(
        invalidate=lambda: recorded.append("invalidate"),
        set_mentor=lambda **kw: recorded.append(kw),
    )
    view = MentorView(
        text="check",
        model_label="m",
        shell=shell,
        control_factory=lambda: SubagentControl(cancellation_factory=Cancellation),
    )
    buffer = view.begin_review()
    assert buffer.control is not None
    assert buffer.role == "mentor"
    assert recorded
