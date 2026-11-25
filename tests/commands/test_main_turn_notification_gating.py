from types import SimpleNamespace

import pytest

from necli.interfaces.cli.commands.activity_display import _notify_turn_done


@pytest.mark.parametrize(
    "waiting,subagents",
    [(True, False), (False, True), (True, True), (False, False)],
)
def test_only_completed_main_turn_notifies(waiting, subagents):
    """Suppress notifications while background commands or subagents are pending"""
    calls = []
    state = SimpleNamespace(
        shell=SimpleNamespace(focused=False),
        agent_run=SimpleNamespace(context=SimpleNamespace(
            waiting_for_background=waiting,
            has_running_subagents=lambda: subagents,
        )),
        notifications=SimpleNamespace(
            notify_turn_finished=lambda **kwargs: calls.append(kwargs),
        ),
    )
    _notify_turn_done(elapsed=80.0, state=state)
    assert bool(calls) == (not waiting and not subagents)
