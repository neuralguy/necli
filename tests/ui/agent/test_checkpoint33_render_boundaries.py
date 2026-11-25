from contextvars import Context

from necli.interfaces.cli.ui.agent.projection import CliAgentProjection
from necli.interfaces.cli.ui.agent.projection_context import get_cli_projection, use_cli_projection
from necli.interfaces.cli.ui.agent.stream_view import is_block_full
from necli.interfaces.cli.ui.agent.subagent_view import SubagentTracker
from necli.interfaces.cli.ui.configuration.legacy_read import use_ui_settings


class _RenderSettings:
    def __init__(self, compact, full=None):
        self.values = {
            "display_full_blocks_compact": compact,
            "display_full_blocks_full": ["*"] if full is None else full,
        }

    def get(self, *, key, default=None):
        return self.values.get(key, default)


class _RecordingSession:
    def __init__(self):
        self.pending_subagent_runs = {}


def test_tracker_prepares_completion_in_its_own_session_once():
    """Keep prepared completions isolated and retain the first completion on repeated stop"""
    first, second = _RecordingSession(), _RecordingSession()
    t1 = SubagentTracker(buffers=[], name="first", session=first)
    t2 = SubagentTracker(buffers=[], name="second", session=second)
    t1.stop(run_id="one")
    t2.stop(run_id="two")
    t1.stop(run_id="another")
    assert set(first.pending_subagent_runs) == {"one"}
    assert set(second.pending_subagent_runs) == {"two"}
    assert first.pending_subagent_runs["one"]["terminal"]["name"] == "first"
    assert second.pending_subagent_runs["two"]["terminal"]["name"] == "second"


def test_projection_context_remains_bound_to_correct_concrete_projection():
    outer, inner = CliAgentProjection(), CliAgentProjection()
    assert get_cli_projection() is None
    with use_cli_projection(outer):
        assert get_cli_projection() is outer
        with use_cli_projection(inner):
            assert get_cli_projection() is inner
        assert get_cli_projection() is outer
    assert get_cli_projection() is None


def test_render_preferences_are_isolated_across_execution_contexts():
    def read_settings(compact):
        with use_ui_settings(settings=_RenderSettings(compact)):
            from necli.interfaces.cli.ui.agent.tool_view import is_block_expanded

            assert is_block_expanded("read") is (compact == ["read"])
            return is_block_full(block_name="read", compact=True)

    assert Context().run(read_settings, ["read"]) is True
    assert Context().run(read_settings, []) is False


def test_compact_render_defaults_are_safe_when_unbound():
    assert not is_block_full(block_name="read", compact=True)
    assert is_block_full(block_name="read", compact=False)
