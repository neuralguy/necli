from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands import mentor_review


class Settings:
    def __init__(self):
        self.enabled = True

    def get(self, *, key, default=None):
        if key == "mentor_enabled":
            return self.enabled
        if key == "mentor_max_rounds":
            return 5
        return default


@pytest.mark.asyncio
async def test_mentor_disable_cancels_inflight_review_and_never_resumes_agent(
    monkeypatch, tmp_path
):
    started = asyncio.Event()
    active = []
    continued = []
    cleared = []

    class SlowSession:
        def __init__(self):
            self.control = None
            self.reset_count = 0

        async def review(self, **_kwargs):
            self.control = asyncio.current_task()
            started.set()
            await asyncio.sleep(120)
            return SimpleNamespace(verdict="FAIL", report="retry agent")

        def cancel_active_review(self):
            active.append("cancelled")
            self.control.cancel()

        def reset(self):
            self.reset_count += 1

    session = SlowSession()
    settings = Settings()
    state = SimpleNamespace(
        mentor=object(),
        mentor_task="initial user task",
        mentor_reviewing=False,
        mentor_session=session,
        mentor_view=None,
        mentor_pending_messages=["x"],
        mentor_files="changed",
        mentor_final="old",
        shell=SimpleNamespace(set_mentor=lambda **kw: cleared.append(kw)),
        session=SimpleNamespace(messages=[SimpleNamespace(role="assistant", content="answer")]),
        agent_run=SimpleNamespace(context=SimpleNamespace(waiting_for_background=False)),
        frontend_services=SimpleNamespace(settings=settings),
        workdir=str(tmp_path),
    )
    monkeypatch.setattr(mentor_review, "_set_activity_status", lambda **_: None)
    monkeypatch.setattr(mentor_review, "_refresh_status", lambda **_: None)
    monkeypatch.setattr(mentor_review, "_mentor_changed_files", lambda **_: "")

    async def continue_work(**_kwargs):
        continued.append(True)
        return True

    task = asyncio.create_task(
        mentor_review._evaluate_completed_mentor(state, continue_work=continue_work)
    )
    await asyncio.wait_for(started.wait(), timeout=4)
    assert state.mentor_reviewing
    settings.enabled = False
    mentor_review._clear_mentor(state)
    await asyncio.wait_for(task, timeout=4)

    assert active == ["cancelled"]
    assert session.reset_count == 1
    assert cleared == [{"text": ""}]
    assert not continued
    assert state.mentor is None and state.mentor_task == ""
    assert state.mentor_pending_messages == []
    assert state.mentor_files == state.mentor_final == ""
    assert not state.mentor_reviewing


@pytest.mark.asyncio
async def test_stale_fail_verdict_is_ignored_if_mentor_disabled_during_remote_review(
    monkeypatch, tmp_path
):
    started, release = asyncio.Event(), asyncio.Event()
    resumed = []

    class NonCancelableSession:
        async def review(self, **_kwargs):
            started.set()
            await release.wait()
            return SimpleNamespace(verdict="FAIL", report="old verdict")

    settings = Settings()
    state = SimpleNamespace(
        mentor=object(),
        mentor_task="task",
        mentor_reviewing=False,
        mentor_session=NonCancelableSession(),
        mentor_view=None,
        session=SimpleNamespace(messages=[]),
        agent_run=SimpleNamespace(context=SimpleNamespace(waiting_for_background=False)),
        frontend_services=SimpleNamespace(settings=settings),
        workdir=str(tmp_path),
    )
    monkeypatch.setattr(mentor_review, "_set_activity_status", lambda **_: None)
    monkeypatch.setattr(mentor_review, "_refresh_status", lambda **_: None)
    monkeypatch.setattr(mentor_review, "_mentor_changed_files", lambda **_: "")

    async def continue_work(**_kwargs):
        resumed.append(True)
        return True

    task = asyncio.create_task(
        mentor_review._evaluate_completed_mentor(state, continue_work=continue_work)
    )
    await asyncio.wait_for(started.wait(), timeout=4)
    settings.enabled = False
    release.set()
    await asyncio.wait_for(task, timeout=4)
    assert resumed == [], "A stale FAIL must not enqueue another primary-agent turn"
    assert not state.mentor_reviewing


@pytest.mark.asyncio
async def test_real_mentor_session_control_cancels_current_review_after_reset(tmp_path):
    """No monkeypatched control: verify real task binding and reset ordering."""
    from necli.application.agent.subagents.control import SubagentControl
    from necli.interfaces.cli.commands.mentor import Mentor, MentorSession

    started = asyncio.Event()
    cancelled = []

    class Scope:
        def cancel(self):
            cancelled.append(True)

    class Runner:
        def __init__(self, **kwargs):
            self.messages = []
            self.control = kwargs["control"]
            self.event_sink = kwargs["event_sink"]

        async def review(self, prompt):
            assert "engineering task" in prompt
            started.set()
            await asyncio.sleep(120)
            return "VERDICT: PASS", 1, None

    session = MentorSession(
        mentor=Mentor(provider_id="mock", model_id="mock", model_label="mock"),
        working_dir=str(tmp_path),
        compress_history=lambda **_kw: asyncio.sleep(0, result=("", "")),
        runner_factory=lambda **kw: Runner(**kw),
        control_factory=lambda: SubagentControl(cancellation_factory=Scope),
        instructions_get=lambda: "",
        executor_factory=lambda **_kw: object(),
    )
    task = asyncio.create_task(
        session.review(task="test task", assistant_result="completed", changed_files="")
    )
    await asyncio.wait_for(started.wait(), timeout=4)
    original_control = session._control
    session.cancel_active_review()
    session.reset()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=4)
    assert cancelled == [True]
    assert original_control.cancel_requested
    assert original_control._cancel_callback is None  # Original task unbound.
    assert session._runner is None and session._control is not original_control
