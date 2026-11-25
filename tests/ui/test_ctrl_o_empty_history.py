from types import SimpleNamespace
from unittest.mock import Mock

from necli.interfaces.cli.commands.activity_display import _ctrl_o_replay
from necli.interfaces.cli.ui.agent.projection import CliAgentProjection


def test_ctrl_o_toggles_before_any_history_is_stored():
    """Allow a partial first tool stream to expand without static history"""
    projection = CliAgentProjection()
    state = SimpleNamespace(projection=projection, agent_queue=SimpleNamespace(busy=True), frontend_services=SimpleNamespace(diagnostics=Mock()))
    _ctrl_o_replay(state=state)
    assert projection.expanded_preview
    _ctrl_o_replay(state=state)
    assert not projection.expanded_preview
