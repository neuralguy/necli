from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

import necli.interfaces.cli.commands.mentor as mentor
from necli.application.agent.subagents.control import SubagentControl
from necli.interfaces.cli.commands.mentor import (
    Mentor,
    MentorSession,
    _MentorRunner,
    _parse_verdict,
)
from necli.interfaces.cli.ui.agent.subagent_view import SubagentBuffer
from necli.resources.prompts.mentor import MENTOR_SYSTEM_PROMPT


class FakeMentorRunner:
    """Record review prompts without touching provider configuration"""

    def __init__(self, *args, **kwargs) -> None:
        """Record the initialization kwargs and review state"""
        self.init_kwargs = kwargs
        self.messages = []
        self.event_sink = kwargs.get("event_sink")
        self.control = kwargs.get("control")
        self.prompts: list = []
        self.error: str | None = None

    def _build_system_prompt(self) -> str:
        """Return the fixed mentor system prompt"""
        return MENTOR_SYSTEM_PROMPT

    async def review(self, prompt: str) -> tuple:
        """Record one review prompt and return a scripted verdict"""
        self.prompts.append(prompt)
        return "VERDICT: PASS\nSUMMARY: ok", 1, self.error


@pytest.fixture
def patched_mentor_runner(monkeypatch):
    """Patch the mentor runner factory to one recording fake"""
    created: list = []

    def factory(*args, **kwargs):
        runner = FakeMentorRunner(*args, **kwargs)
        created.append(runner)
        return runner

    monkeypatch.setattr(mentor, "_MentorRunner", factory)
    return created


def _control():
    return SubagentControl(cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None))


def _runner_factory(**kwargs):
    return mentor._MentorRunner(role="verify", **kwargs)


def _mentor_session(working_dir: str) -> MentorSession:
    """Create one mentor session bound to a fake mentor selection"""
    return MentorSession(
        mentor=Mentor(provider_id="p", model_id="m", model_label="label"),
        working_dir=working_dir,
        compress_history=lambda **kwargs: asyncio.sleep(0, result=("", "")),
        runner_factory=_runner_factory,
        control_factory=_control,
        instructions_get=lambda: "",
        executor_factory=lambda **kw: SimpleNamespace(**kw),
    )


def test_parse_verdict_accepts_pass():
    """Assert a strict first-line pass verdict returns the report unchanged"""
    evaluation = _parse_verdict(report="VERDICT: PASS\nSUMMARY: ok")

    assert evaluation.verdict == "PASS"
    assert evaluation.report == "VERDICT: PASS\nSUMMARY: ok"


def test_parse_verdict_rejects_non_verdict_reports():
    """Assert a report without a strict pass verdict becomes FAIL with guidance"""
    evaluation = _parse_verdict(report="looks fine to me")

    assert evaluation.verdict == "FAIL"
    assert evaluation.report.startswith("VERDICT: FAIL")


def test_parse_verdict_rejects_empty_report():
    """Assert an empty report becomes FAIL"""
    evaluation = _parse_verdict(report="")

    assert evaluation.verdict == "FAIL"


def test_mentor_session_reuses_persistent_conversation(patched_mentor_runner, tmp_path):
    """Assert reviews reuse one runner conversation until reset"""
    session = _mentor_session(working_dir=str(tmp_path))
    first = asyncio.run(session.review(task="t1", assistant_result="r1", changed_files=""))
    second = asyncio.run(session.review(task="t2", assistant_result="r2", changed_files=""))

    assert first.verdict == "PASS"
    assert second.verdict == "PASS"
    assert session._runner is patched_mentor_runner[0]
    assert session._runner.prompts[0].startswith("Review the completed engineering task")
    assert "Re-verify" in session._runner.prompts[1]
    assert session._review_count == 2


def test_mentor_session_reset_starts_fresh(patched_mentor_runner, tmp_path):
    """Assert reset drops the runner and review count"""
    session = _mentor_session(working_dir=str(tmp_path))
    asyncio.run(session.review(task="t1", assistant_result="r1", changed_files=""))
    session.reset()

    assert session._runner is None
    assert session._review_count == 0

    asyncio.run(session.review(task="t2", assistant_result="r2", changed_files=""))

    assert session._runner is patched_mentor_runner[1]
    assert session._review_count == 1


def test_mentor_session_error_raises_runtime_error(patched_mentor_runner, tmp_path, monkeypatch):
    """Assert a failed review raises RuntimeError with the error text"""

    async def failing_review(prompt: str) -> tuple:
        return "", 1, "model exploded"

    session = _mentor_session(working_dir=str(tmp_path))
    asyncio.run(session.review(task="t", assistant_result="r", changed_files=""))
    monkeypatch.setattr(session._runner, "review", failing_review)

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(session.review(task="t2", assistant_result="r2", changed_files=""))

    assert "model exploded" in str(raised.value)


def test_mentor_session_binds_buffer_and_role(patched_mentor_runner, tmp_path):
    """Assert progress and cancellation bind to the current buffer"""
    session = _mentor_session(working_dir=str(tmp_path))
    first_buffer = SubagentBuffer(index=0, prompt="x", control=_control())
    second_buffer = SubagentBuffer(index=0, prompt="y", control=_control())
    asyncio.run(
        session.review(task="t", assistant_result="r", changed_files="", buffer=first_buffer)
    )
    runner = session._runner

    assert runner.control is first_buffer.control
    assert runner.event_sink.buffer is first_buffer
    assert runner.init_kwargs.get("role") == "verify"

    asyncio.run(
        session.review(task="t2", assistant_result="r2", changed_files="", buffer=second_buffer)
    )

    assert runner is session._runner
    assert runner.control is second_buffer.control
    assert runner.event_sink.buffer is second_buffer


def test_mentor_session_compresses_history_between_reviews(
    patched_mentor_runner, tmp_path, monkeypatch
):
    """Assert the second review compresses the conversation into one summary message"""
    compressed_calls: list = []

    async def fake_compress(*, history_text, action):
        compressed_calls.append((history_text, action))
        return "compressed summary", "model-x"

    session = MentorSession(
        mentor=Mentor(provider_id="p", model_id="m", model_label="label"),
        working_dir=str(tmp_path),
        compress_history=fake_compress,
        runner_factory=_runner_factory,
        control_factory=_control,
        instructions_get=lambda: "",
        executor_factory=lambda **kw: SimpleNamespace(**kw),
    )
    asyncio.run(session.review(task="t1", assistant_result="r1", changed_files=""))
    runner = session._runner
    runner.messages.append(
        type("AIM", (), {"type": None, "content": "VERDICT: PASS\nSUMMARY: ok"})()
    )

    async def fake_call_model() -> tuple:
        return "VERDICT: PASS\nSUMMARY: ok", []

    monkeypatch.setattr(type(runner), "_call_model", fake_call_model, raising=False)
    asyncio.run(session.review(task="t2", assistant_result="r2", changed_files=""))

    assert len(compressed_calls) == 1
    assert compressed_calls[0][1] == "compress"
    assert "VERDICT: PASS" in compressed_calls[0][0]
    assert len(runner.messages) >= 1
    assert "[Compressed mentor context]" in runner.messages[0].content


def test_mentor_runner_review_builds_persistent_session(monkeypatch, tmp_path):
    """Assert one real runner review appends system and user messages once"""

    async def fake_call_model(runner) -> tuple:
        return "VERDICT: PASS\nSUMMARY: checked", []

    monkeypatch.setattr(_MentorRunner, "_call_model", fake_call_model)
    runner = _MentorRunner(
        index=0,
        prompt="",
        provider_id="p",
        model_id="m",
        proof="x",
        event_sink=mentor.MentorEventSink(buffer=None),
        run_id="mentor-test",
        control=mentor.SubagentControl(
            cancellation_factory=lambda: SimpleNamespace(cancel=lambda: None)
        ),
        lease=None,
        role="verify",
        project_root=str(tmp_path),
        model_access=SimpleNamespace(),
        prompt_assembler=SimpleNamespace(),
        prompt_builder=SimpleNamespace(),
        build_system_extension=lambda **kw: "",
        catalog=SimpleNamespace(descriptors=lambda **kw: ()),
        executor=SimpleNamespace(),
        store=SimpleNamespace(),
        foreground_timeout_seconds=30,
        diagnostics=SimpleNamespace(),
        system_prompt=MENTOR_SYSTEM_PROMPT,
    )
    text, _iterations, error = asyncio.run(runner.review(prompt="review one"))

    assert error is None
    assert text == "VERDICT: PASS\nSUMMARY: checked"
    assert [type(m).__name__ for m in runner.messages] == [
        "SystemMessage",
        "HumanMessage",
        "AIMessage",
    ]
    assert "review one" in runner.messages[1].content

    asyncio.run(runner.review(prompt="review two"))
    system_count = sum(1 for m in runner.messages if type(m).__name__ == "SystemMessage")

    assert system_count == 1
