import pytest

from necli.application.agent.lifecycle_operations import clean_for_save
from necli.application.agent.sanitizer import sanitize_response
from necli.application.agent.stream_parser import _clean_display_text


@pytest.mark.parametrize(
    "text",
    [
        "<think>reasoning</think>\nanswer",
        "<think>unfinished reasoning",
        "before <THINK>reasoning</THINK> after",
        "<think>first</think> answer <think>second</think>",
        "answer without tags",
    ],
)
@pytest.mark.parametrize("process", [sanitize_response, _clean_display_text, clean_for_save])
def test_response_processing_preserves_inline_think_blocks(process, text):
    """Preserve complete and unfinished inline reasoning in response processing"""
    assert process(text=text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('<th scope="col">heading</th>', "heading"),
        ('<div class="answer">answer</div>', "answer"),
    ],
)
def test_response_sanitizer_still_removes_presentation_html(text, expected):
    """Remove presentation elements without confusing tag-name prefixes"""
    assert sanitize_response(text=text) == expected
