from contextvars import Context

import pytest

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
        self.subagent_runs = []

    def add_subagent_run(self, data):
        self.subagent_runs.append(data)


def test_tracker_persists_once_through_its_own_callback():
    first, second = _RecordingSession(), _RecordingSession()
    first_saved, second_saved = [], []
    t1 = SubagentTracker(
        buffers=[],
        name="first",
        session=first,
        save_session=lambda *, session: first_saved.append(session),
    )
    t2 = SubagentTracker(
        buffers=[],
        name="second",
        session=second,
        save_session=lambda *, session: second_saved.append(session),
    )
    t1.stop()
    t2.stop()
    t1.stop()
    assert first_saved == [first] and second_saved == [second]
    assert [run["name"] for run in first.subagent_runs] == ["first"]
    assert [run["name"] for run in second.subagent_runs] == ["second"]


def test_tracker_fails_explicitly_if_persistence_was_not_composed():
    tracker = SubagentTracker(buffers=[], session=_RecordingSession())
    with pytest.raises(RuntimeError, match="persistence is not configured"):
        tracker.stop()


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
