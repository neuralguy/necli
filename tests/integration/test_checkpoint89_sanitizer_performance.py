from __future__ import annotations

from time import perf_counter

import pytest

from necli.application.agent.sanitizer import sanitize_response


@pytest.mark.parametrize("prefix", ["", "hello", "some_very_long_word"])
def test_proxy_resume_removal_preserves_behavior(prefix):
    assert sanitize_response(prefix + "*resume* final") == "final"


def test_long_unbroken_model_answer_is_sanitized_in_bounded_time():
    # Previously the unanchored \\w* prefix tried again from every letter,
    # taking quadratic time even if no *resume* marker was present.
    text = "a" * 200_000 + ","
    started = perf_counter()
    assert sanitize_response(text) == text
    assert perf_counter() - started < 2.0, "Sanitizer scans must not be quadratic"
