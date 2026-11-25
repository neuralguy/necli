import asyncio

from necli.core.models.interaction import PollRequest, PollStep
from necli.interfaces.cli.commands import poll_interaction


def test_poll_uses_terminal_even_without_telegram(monkeypatch):
    seen = []

    def terminal_poll(steps):
        seen.extend(steps)
        return [
            {"question": "Language?", "answer": "Russian"},
            {"question": "Tools?", "answer": ["Read", "Shell"]},
        ]

    monkeypatch.setattr(poll_interaction, "run_poll_sync", terminal_poll)
    request = PollRequest(
        steps=(
            PollStep(question="Language?", options=("English", "Russian")),
            PollStep(question="Tools?", options=("Read", "Shell"), multiple=True),
        )
    )
    answers = asyncio.run(poll_interaction.TerminalInteractionPort().poll(request=request))
    assert [answer.selections for answer in answers] == [("Russian",), ("Read", "Shell")]
    assert seen == [
        {"question": "Language?", "options": ["English", "Russian"], "multiple": False},
        {"question": "Tools?", "options": ["Read", "Shell"], "multiple": True},
    ]

