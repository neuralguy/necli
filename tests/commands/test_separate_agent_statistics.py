from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from rich.console import Console

from necli.interfaces.cli.commands import git_status
from necli.interfaces.cli.commands.menus.stats import (
    Snapshot,
    _section_history,
    _section_session,
    collect,
)
from necli.interfaces.cli.ui.agent import replay
from necli.interfaces.cli.ui.agent.render_store import RenderStore
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.overlays import cell_width


pytestmark = pytest.mark.usefixtures("bound_ui_settings")


def test_session_statistics_separate_free_subagent_usage():
    """Keep main and subagent counters separate even without billed cost"""
    session = SimpleNamespace(
        title="Example", id="example", last_model="shared", context_tokens=100,
        messages=[], compressions=[], assistant_usage=lambda: iter(()), total_cost=0.0, subagent_cost=0.0,
        input_tokens=100, output_tokens=50, cache_read_tokens=10,
        subagent_input_tokens=200, subagent_output_tokens=70, subagent_cache_read_tokens=20,
        updated_at=10.0, created_at=0.0,
    )
    catalog = Mock()
    catalog.get_context_limit.return_value = 8192
    snap = collect(session=session, catalog=catalog)
    assert (snap.billed_input, snap.output, snap.cache_read) == (100, 50, 10)
    assert (snap.subagent_input, snap.subagent_output, snap.subagent_cache_read) == (200, 70, 20)
    body = _section_session(snap=snap, width=100)
    text = "\n".join(plain for plain, styled in body.rows)
    assert tr(key="stats.metric_main").capitalize() in text
    assert tr(key="stats.metric_subagents").capitalize() in text


def test_session_statistics_share_agent_columns_and_transpose_on_narrow_terminals():
    """Align role rows on wide terminals and preserve both roles in narrow tables"""
    snap = Snapshot(billed_input=100, output=50, subagent_input=200, subagent_output=70)
    wide = _section_session(snap=snap, width=140)
    main = next(plain for plain, styled in wide.rows if tr(key="stats.metric_main").capitalize() in plain)
    subagents = next(plain for plain, styled in wide.rows if tr(key="stats.metric_subagents").capitalize() in plain)
    assert main.index("100") == subagents.index("200")
    narrow = _section_session(snap=snap, width=60)
    heading = next(plain for plain, styled in narrow.rows if tr(key="stats.metric_subagents").capitalize() in plain)
    assert tr(key="stats.overview_main_short") in heading
    assert all(cell_width(s=plain) < 60 for plain, styled in narrow.rows)


def test_history_statistics_separate_roles_using_same_model():
    """Render two role rows without counting the same model usage twice"""
    stats = {
        "total_sessions": 1, "total_messages": 1,
        "total_input_tokens": 300, "total_output_tokens": 120, "total_cost": 3.0,
        "total_cache_read_tokens": 30, "subagent_cache_read_tokens": 20,
        "subagent_input_tokens": 200, "subagent_output_tokens": 70, "subagent_cost": 2.0,
        "by_model": {"shared": {"sessions": 1, "messages": 1, "input_tokens": 300, "output_tokens": 120, "cost": 3.0, "cache_read_tokens": 30}},
        "subagents_by_model": {"shared": {"input_tokens": 200, "output_tokens": 70, "cache_read_tokens": 20, "cost": 2.0}},
    }
    body = _section_history(width=100, selected=0, period=None, stats=stats)
    assert len(body.rows) == 2
    assert tr(key="stats.metric_subagents") in body.rows[0][0]
    assert tr(key="stats.metric_main") in body.rows[1][0]
    assert "270" in body.rows[0][0]
    assert "150" in body.rows[1][0]
    assert stats["by_model"]["shared"]["input_tokens"] == 300
    assert "↑180" in "\n".join(body.foot)
    main_body = _section_history(width=100, selected=1, period=None, stats=stats)
    assert "↑90" in "\n".join(main_body.foot)


def test_status_header_separates_usage_and_handles_narrow_width(monkeypatch, bound_ui_settings):
    """Render separate usage on wide terminals and stay bounded on narrow ones"""
    monkeypatch.setattr(git_status, "_git_section", lambda **kwargs: "")
    session = SimpleNamespace(
        message_count=1, cache_read_tokens=10, input_tokens=100, output_tokens=50,
        subagent_input_tokens=200, subagent_output_tokens=70, subagent_cache_read_tokens=20,
        context_tokens=100, total_cost=3.0, subagent_cost=2.0,
    )
    state = SimpleNamespace(
        session=session, mascot_hooks=None, cur_model="shared", workdir="/tmp", mode_state={"mode": "agent"},
        frontend_services=SimpleNamespace(
            settings=bound_ui_settings,
            providers=Mock(), diagnostics=Mock(),
        ),
    )
    monkeypatch.setattr(git_status.shutil, "get_terminal_size", lambda **kwargs: SimpleNamespace(columns=240))
    line = git_status.build_status_line(state=state)
    assert "main ♻10 ↑90 ↓50" in line
    assert "sub ♻20 ↑180 ↓70" in line
    assert line.count("≈$") == 2
    assert "≈$3" not in line

    session.total_cost = 0.0
    session.subagent_cost = 0.0
    assert git_status.build_status_line(state=state).count("≈$") == 2
    monkeypatch.setattr(git_status.shutil, "get_terminal_size", lambda **kwargs: SimpleNamespace(columns=80))
    assert git_status._visible_len(value=git_status.build_status_line(state=state)) <= 72


def test_working_replay_displays_separate_subagent_tokens(monkeypatch):
    """Replay persisted subagent counters independently of main-agent counters"""
    output = StringIO()
    console = Console(file=output, width=120)
    monkeypatch.setattr(replay, "_out", lambda: console)
    store = RenderStore()
    store.add(kind="working", payload={
        "input_tokens": 100, "output_tokens": 50,
        "subagent_input_tokens": 200, "subagent_output_tokens": 70,
        "subagent_cache_read_tokens": 20,
        "ai_requests": 3, "calls": 2,
        "subagent_ai_requests": 2, "subagent_calls": 3,
    })
    replay._replay_item(item=store.items[0], show_tool_combined=Mock(), show_command=Mock(), render_md_panel=Mock())
    assert "↑100" in output.getvalue()
    assert "↑180" in output.getvalue()
    assert "  ├ main 3 ⟳ · 2 ⚒︎ · ♻0 ↑100 ↓50" in output.getvalue()
    assert "  └ subagents 2 ⟳ · 3 ⚒︎ · ♻20 ↑180 ↓70" in output.getvalue()
