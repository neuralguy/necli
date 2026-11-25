from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from necli.interfaces.cli.ui.shell import Shell


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A complete answer", "A complete answer"),
        ("[HAPPY]Hello[neutral]", "Hello"),
        ("", ""),
    ],
)
async def test_mascot_answer_appears_in_one_redraw(text: str, expected: str) -> None:
    """Display only the complete answer and completion state without yielding"""
    frames = []
    shell = SimpleNamespace(
        _mascot_question="question",
        _mascot_answer="Thinking...",
        _mascot_complete=False,
    )

    def invalidate() -> None:
        """Capture the state supplied to each redraw"""
        frames.append((shell._mascot_answer, shell._mascot_complete))

    shell.invalidate = invalidate
    request = Shell.mascot_reveal(self=shell, question="question", text=text)

    with pytest.raises(StopIteration):
        request.send(None)

    assert frames == [(expected, True)]


@pytest.mark.asyncio
async def test_mascot_answer_ignores_replaced_question() -> None:
    """Keep a newer request untouched when an old answer arrives"""
    shell = SimpleNamespace(
        _mascot_question="new question",
        _mascot_answer="Thinking...",
        _mascot_complete=False,
        invalidate=Mock(),
    )
    await Shell.mascot_reveal(self=shell, question="old question", text="Old answer")
    assert shell._mascot_answer == "Thinking..."
    assert shell._mascot_complete is False
    shell.invalidate.assert_not_called()
