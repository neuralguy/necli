from __future__ import annotations

from time import perf_counter

from necli.application.agent.sanitizer import sanitize_response


def test_long_unbroken_model_answer_is_sanitized_in_bounded_time():
    text = "a" * 200_000 + ","
    started = perf_counter()
    assert sanitize_response(text) == text
    assert perf_counter() - started < 2.0, "Sanitizer scans must not be quadratic"
