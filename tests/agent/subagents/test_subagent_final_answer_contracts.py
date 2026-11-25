"""Contract checking and bounded no-tool recovery regression tests."""
import asyncio

import pytest
from unittest.mock import Mock

from necli.application.agent.subagents.contracts import (
    FinalAnswerGuard, validate_final_answer,
)
from necli.core.models.provider_messages import HumanMessage
from tests.agent.subagents.helpers import control, runner


def test_standalone_headers_support_markdown_but_not_embedded_mentions():
    assert validate_final_answer(
        "# FINDINGS:\nreason\n**CODE**\nfoo - 1:2\n**IMPORTS**\nfoo - bar",
        role="scout",
    ) == ()
    assert validate_final_answer(
        "The FINDINGS and IMPORTS are below somewhere", role="scout", code=True,
    ) == ("missing heading FINDINGS", "missing heading CODE", "missing heading IMPORTS")
    assert validate_final_answer(
        "FINDINGS\nfile\nCODE\nfile - 1:2\nIMPORTS\nimports", role="scout",
    ) == ()
    assert validate_final_answer("**FINDINGS:**\na.py\n**CODE:**\na.py - 1:2\n**IMPORTS:**\nnone", role="scout") == ()


def test_text_scout_only_checks_findings_and_only_requests_that_heading():
    """Keep source-mode requirements out of text-mode validation and corrections"""
    assert validate_final_answer(answer="FINDINGS\nDetailed answer", role="scout") == ()
    assert validate_final_answer(answer="FINDINGS\nCODE\nnot a range\nIMPORTS", role="scout") == ()
    assert validate_final_answer(answer="FINDINGS\nSummary", role="scout", code=True) == (
        "missing heading CODE", "missing heading IMPORTS",
    )
    guard = FinalAnswerGuard(role="scout")
    assert guard.should_continue(text="missing", called_tools=False)
    assert "FINDINGS" in guard.pending_message
    assert "CODE" not in guard.pending_message
    assert "IMPORTS" not in guard.pending_message
    assert not guard.should_continue(text="FINDINGS\nDetailed answer", called_tools=False)


def test_all_role_headings_and_rejected_aliases():
    body = "IMPLEMENTATION\nfixed\nCHANGED\na.py - changed\nVERIFICATION\npytest - pass"
    assert validate_final_answer(body, role="implement") == ()

    for role in ("implementer", "verifier"):
        with pytest.raises(expected_exception=KeyError):
            validate_final_answer(answer=body, role=role)

    assert validate_final_answer("anything", role="merge") == ()


def test_verify_goal_covers_exact_runtime_ids():
    text = (
        "CHECKED\npytest - pass\nGOAL\n[2.1] first - ✅\n[2.2] second - ❌\n"
        "OUTSTANDING\nsecond - now bad; expected good"
    )
    assert validate_final_answer(text, role="verify", goal_ids=["2.1", "2.2"]) == ()
    errors = validate_final_answer(text, role="verify", goal_ids=["2.1", "2.3"])
    assert len(errors) == 1
    assert "[2.3]" in errors[0]
    assert "[2.2]" in errors[0]
    assert validate_final_answer(text.replace("[2.2]", "[2.1]"), role="verify", goal_ids=["2.1", "2.2"])


def test_format_reminders_continue_without_a_retry_limit():
    """Keep requesting a corrected report instead of failing after repeated malformed answers"""
    guard = FinalAnswerGuard(role="scout", code=True)

    for _ in range(8):
        assert guard.should_continue(text="done", called_tools=False)
        assert guard.pending_message == (
            "Continue the task with the appropriate tool call, or return your final answer "
            "in the required format. Required standalone headings: FINDINGS, CODE, IMPORTS. "
            "Format warnings: missing heading FINDINGS; missing heading CODE; missing heading IMPORTS"
        )


def test_tool_call_clears_format_reminder_and_valid_answer_finishes():
    guard = FinalAnswerGuard(role="implement")
    assert guard.should_continue(text="oops", called_tools=False)
    assert guard.should_continue(text="", called_tools=True)
    assert guard.pending_message is None
    assert guard.should_continue(text="oops", called_tools=False)
    assert not guard.should_continue(
        text="IMPLEMENTATION\ndone\nCHANGED\nx.py - edit\nVERIFICATION\nunit - pass",
        called_tools=False,
    )


def test_runner_nudges_and_preserves_history_without_exhaustion(tmp_path, monkeypatch):
    worker = runner(
        index=0, prompt="task", provider_id="p", model_id="m", proof="proof",
        event_sink=Mock(),
        run_id="run", control=control(), lease=None, role="scout", project_root=str(tmp_path),
    )
    answers = iter(["missing", "FINDINGS\nfile located\nCODE\na.py - 2:5\nIMPORTS\na.py - b"])
    async def model_call():
        return next(answers), []
    monkeypatch.setattr(worker, "_call_model", model_call)
    final, iterations, error = asyncio.run(worker.run())
    assert error is None
    assert iterations == 2
    assert final.startswith("FINDINGS")
    nudges = [message.content for message in worker.messages if isinstance(message, HumanMessage)]
    assert len(nudges) == 2  # original task + correction
    assert "Format warnings: missing heading FINDINGS" in nudges[-1]


def test_runner_accepts_corrected_report_after_many_reminders(tmp_path, monkeypatch):
    worker = runner(
        index=0, prompt="task", provider_id="p", model_id="m", proof="proof",
        event_sink=Mock(), run_id="run", control=control(), lease=None, role="scout",
        project_root=str(tmp_path),
    )
    answers = iter([*["I stopped"] * 6, "FINDINGS\nCompleted"])

    async def model_call():
        """Correct the report only after exceeding the former retry ceiling"""
        return next(answers), []
    monkeypatch.setattr(worker, "_call_model", model_call)
    final, iterations, error = asyncio.run(worker.run())
    assert (final, iterations, error) == ("FINDINGS\nCompleted", 7, None)
    assert len([m for m in worker.messages if isinstance(m, HumanMessage)]) == 7
    assert worker.diagnostics.record.call_count == 6
    assert all(call.kwargs["level"] == "WARNING" for call in worker.diagnostics.record.call_args_list)
