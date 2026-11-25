from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import Application
from prompt_toolkit.application.current import set_app
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import DummyOutput

from necli.application.prompts.runtime_events import format_runtime_event
from necli.application.sessions.session import Session
from necli.interfaces.cli.commands.menus.stats import (
    Snapshot,
    StatsOverlay,
    Turn,
    _section_history,
    _section_session,
    _section_turns,
    _static_summary,
    collect,
)
from necli.interfaces.cli.ui.configuration.i18n import t as tr
from necli.interfaces.cli.ui.overlays import cell_width, strip_ansi
from necli.interfaces.cli.ui.shell_layout import ShellLayoutMixin

pytestmark = pytest.mark.usefixtures("bound_ui_settings")


@pytest.fixture(autouse=True)
def overview_language(monkeypatch, bound_ui_settings):
    """Give the isolated UI fixture writable in-memory language preferences"""
    values = {}
    monkeypatch.setattr(
        bound_ui_settings, "_general",
        SimpleNamespace(
            get=lambda *, key, default=None: values.get(key, default),
            set_value=lambda *, key, value: values.update({key: value}),
        ),
    )


@pytest.fixture
def overview_snapshot() -> Snapshot:
    """Provide representative session totals with both agent roles"""
    snap = Snapshot(
        title="Обновление API",
        model="gpt-5",
        context_used=39_600,
        context_limit=128_000,
        billed_input=1_580_000,
        output=38_200,
        reasoning=12_400,
        cache_read=1_460_000,
        total_cost=2.37,
        subagent_cost=0.53,
        subagent_input=242_000,
        subagent_output=7_800,
        subagent_cache_read=210_000,
        elapsed=2520,
        compression_count=2,
        turns=[
            Turn(
                num=index + 1, ts=0, prompt="Update API", model="gpt-5",
                prompt_tokens=0, input_tokens=0, output_tokens=0,
                reasoning=0, cache_read=0, cost=0, wall=0, replies=1,
            )
            for index in range(18)
        ],
    )
    snap.turns[0].replies = 30
    return snap


@pytest.fixture
def overview_session() -> tuple[Session, Mock]:
    """Create a real session through its message and subagent accounting paths"""
    catalog = Mock()
    catalog.get_pricing.return_value = (2.0, 8.0)
    catalog.get_context_limit.return_value = 8192
    counter = Mock()
    counter.count.return_value = 10
    session = Session(
        session_id="stats-overview", title="Обновление API",
        pricing=catalog, token_counter=counter,
    )
    session.add_user_message(content="Update API", model="gpt-5")
    session.add_assistant_message(
        content="Updated", model="gpt-5",
        usage={"input": 1500, "output": 300, "cache_read": 1000, "reasoning": 100},
    )
    session.add_subagent_usage(
        input_tokens=200, output_tokens=70, cache_read_tokens=20, model="gpt-5",
    )
    return session, catalog


@pytest.mark.parametrize("event_before_user", [False, True])
def test_stats_turns_only_start_from_user_messages(overview_session, event_before_user):
    """Keep runtime events out of turns while retaining continuation usage"""
    session, catalog = overview_session
    event = session.add_runtime_event(
        content=format_runtime_event(kind="background_work_finished", content="Task completed"),
        model="gpt-5",
    )

    if event_before_user:
        session.messages.remove(event)
        session.messages.insert(0, event)

    session.add_assistant_message(
        content="Background result processed", model="gpt-5",
        usage={"input": 200, "output": 50},
    )
    session.add_user_message(content="Next task", model="gpt-5")
    session.add_assistant_message(
        content="Done", model="gpt-5", usage={"input": 100, "output": 20},
    )

    snap = collect(session=session, active_model="gpt-5", catalog=catalog)

    assert [(turn.num, turn.prompt) for turn in snap.turns] == [
        (1, "Update API"), (2, "Next task"),
    ]
    assert [(turn.replies, turn.input_tokens, turn.output_tokens) for turn in snap.turns] == [
        (2, 1700, 350), (1, 100, 20),
    ]
    assert snap.turns[0].cost == pytest.approx(0.0044)


@pytest.mark.parametrize("language", ["en", "ru"])
def test_overview_groups_summary_context_and_role_usage(
    bound_ui_settings, overview_snapshot, language,
):
    """Show one framed grid with nonduplicated totals and aligned numeric columns"""
    bound_ui_settings.set_value(key="language", value=language)
    body = _section_session(snap=overview_snapshot, width=100)
    lines = [plain for plain, _styled in body.rows]
    text = "\n".join(lines)
    main = next(line for line in lines if tr(key="stats.metric_main").capitalize() in line)
    subagents = next(line for line in lines if tr(key="stats.metric_subagents").capitalize() in line)
    assert body.selectable is False
    assert text.count("$2.37") == 1
    assert text.count("1.87M") == 1
    assert text.count("$1.84") == 1
    assert text.count("$0.5300") == 1
    assert "120.0K" in main and "32.0K" in subagents
    assert "1.46M" in main and "210.0K" in subagents
    assert "38.2K" in main and "7.8K" in subagents
    assert "31%" in text
    assert "39.6K / 128.0K" in text
    assert "88.4K" in text
    assert "91.7%" in text
    assert tr(key="stats.overview_compressions", n=2) in text
    assert tr(key="stats.overview_replies", n=47) in text
    assert tr(key="stats.overview_reasoning", n="12.4K") in text


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("width", [44, 48, 60, 80, 100, 160])
def test_overview_bounds_grid_and_transposes_narrow_tables(
    bound_ui_settings, overview_snapshot, language, width,
):
    """Fit both roles and their metrics without overflowing terminal cell bounds"""
    bound_ui_settings.set_value(key="language", value=language)
    body = _section_session(snap=overview_snapshot, width=width)
    text = "\n".join(plain for plain, _styled in body.rows)
    assert all(cell_width(s=plain) < width for plain, _styled in body.rows)
    assert "stats." not in text
    assert "$1.84" in text
    assert "$0.5300" in text
    assert "120.0K" in text
    assert "210.0K" in text

    if width <= 60:
        heading = next(
            plain for plain, _styled in body.rows
            if tr(key="stats.metric_subagents").capitalize() in plain
        )
        assert tr(key="stats.overview_main_short") in heading


@pytest.mark.parametrize("language", ["en", "ru"])
def test_overview_compacts_to_the_available_height(
    bound_ui_settings, overview_snapshot, language,
):
    """Preserve role costs, usage and context while reducing secondary details"""
    bound_ui_settings.set_value(key="language", value=language)
    body = _section_session(
        snap=replace(overview_snapshot, reasoning=0), width=100,
        budget=10, navigation="  overview  turns  history",
    )
    text = "\n".join(plain for plain, _styled in body.rows)
    assert len(body.rows) <= 10
    assert "$2.37" in text
    assert "$1.84" in text
    assert "$0.5300" in text
    assert "31%" in text
    assert "39.6K / 128.0K" in text
    assert tr(key="stats.overview_min_height") not in text
    assert text.count(overview_snapshot.title) == 1
    assert tr(key="stats.overview_replies", n=47) not in text


@pytest.mark.parametrize("language", ["en", "ru"])
def test_overview_without_subagents_does_not_repeat_the_total_cost(
    bound_ui_settings, overview_snapshot, language,
):
    """Omit the auxiliary role and redundant per-agent cost for a solo session"""
    bound_ui_settings.set_value(key="language", value=language)
    snap = replace(
        overview_snapshot, subagent_cost=0, subagent_input=0,
        subagent_output=0, subagent_cache_read=0,
    )
    body = _section_session(snap=snap, width=100)
    text = "\n".join(plain for plain, _styled in body.rows)
    assert text.count("$2.37") == 1
    assert tr(key="stats.metric_subagents").capitalize() not in text
    assert "120.0K" in text
    assert "1.46M" in text
    assert "$0.5300" not in text


@pytest.mark.parametrize("language", ["en", "ru"])
def test_overview_empty_state_keeps_context_visible(bound_ui_settings, language):
    """Explain how usage appears instead of displaying a table of empty counters"""
    bound_ui_settings.set_value(key="language", value=language)
    body = _section_session(
        snap=Snapshot(model="gpt-5", context_used=1500, context_limit=8192),
        width=100,
    )
    text = "\n".join(plain for plain, _styled in body.rows)
    assert tr(key="stats.overview_empty") in text
    assert tr(key="stats.overview_empty_action") in text
    assert tr(key="stats.metric_main").capitalize() not in text
    assert "gpt-5" in text
    assert "1.5K / 8.2K" in text


@pytest.mark.parametrize(
    ("used", "warning_key", "percent"),
    [(115_200, "stats.overview_context_low", "90%"),
     (153_600, "stats.overview_context_full", "120%")],
)
def test_overview_warns_without_overfilling_the_context_bar(
    overview_snapshot, used, warning_key, percent,
):
    """Keep factual percentages and text warnings when context headroom is low"""
    body = _section_session(
        snap=replace(overview_snapshot, context_used=used), width=100,
    )
    text = "\n".join(plain for plain, _styled in body.rows)
    assert percent in text
    assert tr(key=warning_key) in text


def test_overview_unknown_context_limit_is_not_shown_as_zero(overview_snapshot):
    """Distinguish unavailable context metadata from an empty context"""
    body = _section_session(
        snap=replace(overview_snapshot, context_limit=0), width=100,
    )
    text = "\n".join(plain for plain, _styled in body.rows)
    assert "—" in text
    assert "0%" not in text
    assert " / 0" not in text


@pytest.mark.parametrize(("width", "budget"), [(30, 20), (100, 3)])
def test_overview_reports_an_insufficient_grid(overview_snapshot, width, budget):
    """Show a short resize instruction rather than an incomplete usage table"""
    body = _section_session(snap=overview_snapshot, width=width, budget=budget)
    assert len(body.rows) == 1
    assert cell_width(s=body.rows[0][0]) < width
    assert "$1.84" not in body.rows[0][0]


def test_overview_fits_wide_unicode_title_and_model(overview_snapshot):
    """Measure long Unicode metadata by terminal cells rather than character count"""
    body = _section_session(
        snap=replace(
            overview_snapshot, title="会話 👩‍💻 e\u0301 " * 20,
            model="模型 👩‍💻 e\u0301 " * 20,
        ),
        width=100, navigation="  overview  turns  history",
    )
    assert all(cell_width(s=plain) == 92 for plain, _styled in body.rows)


def test_collect_and_static_summary_use_real_session_accounting(overview_session):
    """Exercise collection and noninteractive output through real session accounting"""
    session, catalog = overview_session
    snap = collect(session=session, catalog=catalog)
    assert snap.billed_input == 1500
    assert snap.cache_read == 1000
    assert snap.output == 300
    assert snap.subagent_input == 200
    assert snap.compression_count == 0
    assert snap.reasoning == 100
    text = strip_ansi(s=_static_summary(
        session=session, period=None,
        sessions=SimpleNamespace(get_statistics=lambda *, days: {}),
        catalog=catalog, diagnostics=Mock(),
    ))
    assert "500" in text
    assert "1.0K" in text
    assert "300" in text
    assert "180" in text
    assert "70" in text
    assert tr(key="stats.metric_subagents").capitalize() in text


def test_overview_renders_in_prompt_toolkit_and_survives_resize_and_navigation(
    bound_ui_settings, overview_session, stats_history,
):
    """Exercise the actual terminal renderer, shell overlay path and key handling"""
    session, catalog = overview_session
    overlay = StatsOverlay(
        session=session, sessions=SimpleNamespace(get_statistics=lambda *, days: {}),
        catalog=catalog, diagnostics=Mock(),
    )
    overlay._sessions = SimpleNamespace(get_statistics=lambda *, days: stats_history)
    dimensions = {"columns": 100, "rows": 32, "budget": 24}
    shell = SimpleNamespace(
        overlay=overlay, _width=lambda: dimensions["columns"],
        overlay_budget=lambda: dimensions["budget"], _frame_id=lambda: 0,
        _ovl_cache=None, ui=SimpleNamespace(settings=bound_ui_settings),
    )
    overlay.shell = shell
    output = DummyOutput()
    output.get_size = lambda: Size(rows=dimensions["rows"], columns=dimensions["columns"])

    def content():
        """Render through the production shell overlay cache and clipping path"""
        return ANSI(value=ShellLayoutMixin._overlay_ansi(self=shell))

    with create_pipe_input() as terminal_input:
        app = Application(
            layout=Layout(container=Window(
                content=FormattedTextControl(text=content), wrap_lines=False,
            )),
            input=terminal_input, output=output,
        )

        for width, rows, budget in [(100, 32, 24), (60, 28, 23), (100, 20, 10), (100, 32, 24)]:
            dimensions.update(columns=width, rows=rows, budget=budget)
            app.render_counter += 1

            with set_app(app=app):
                app.renderer.render(app=app, layout=app.layout)

            screen = app.renderer.last_rendered_screen
            assert screen is not None
            rendered = "\n".join(
                "".join(screen.data_buffer[row][column].char for column in range(width))
                for row in range(rows)
            )
            assert tr(key="stats.metric_subagents").capitalize() in rendered
            assert "gpt-5" in rendered
            assert len(overlay.render(width=width).splitlines()) <= budget

        assert overlay.expand_height is True
        overlay.handle_key(key="right", event=None)
        assert overlay.section == 1
        assert overlay.expand_height is True
        app.renderer.render(app=app, layout=app.layout)
        assert "Update API" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(self=shell))
        overlay.handle_key(key="right", event=None)
        assert overlay.section == 2
        assert "model-01" in strip_ansi(s=ShellLayoutMixin._overlay_ansi(self=shell))

        for section_index in (1, 2):
            overlay.section = section_index

            for width, rows, budget in [(100, 32, 24), (44, 28, 16), (100, 20, 10)]:
                dimensions.update(columns=width, rows=rows, budget=budget)
                app.render_counter += 1

                with set_app(app=app):
                    app.renderer.render(app=app, layout=app.layout)

                screen = app.renderer.last_rendered_screen
                rendered = "\n".join(
                    "".join(screen.data_buffer[row][column].char for column in range(width))
                    for row in range(rows)
                )
                assert tr(key="stats.col_cost") in rendered
                assert len(overlay.render(width=width).splitlines()) <= budget

        overlay.section = 2
        overlay.handle_key(key="left", event=None)
        overlay.handle_key(key="left", event=None)
        assert overlay.section == 0
        loop = asyncio.new_event_loop()

        try:
            overlay.future = loop.create_future()
            overlay.handle_key(key="escape", event=None)
            assert overlay.future.done()
            assert overlay.future.result() is None
        finally:
            loop.close()


@pytest.fixture
def stats_history():
    """Provide persisted model aggregates with one shared subagent model"""
    models = {
        f"model-{index:02d}": {
            "sessions": 1, "messages": 2, "input_tokens": 1500,
            "output_tokens": 300, "cache_read_tokens": 1000, "cost": 0.1,
        }
        for index in range(16)
    }
    return {
        "total_sessions": 16, "total_messages": 32,
        "total_input_tokens": 24000, "total_output_tokens": 4800,
        "total_cache_read_tokens": 16000, "total_cost": 1.6,
        "subagent_input_tokens": 200, "subagent_output_tokens": 70,
        "subagent_cache_read_tokens": 20, "subagent_cost": 0.03,
        "by_model": models,
        "subagents_by_model": {
            "model-00": {"input_tokens": 200, "output_tokens": 70,
                         "cache_read_tokens": 20, "cost": 0.03},
        },
    }


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("width", [34, 50, 70, 84])
def test_stats_tables_fit_and_show_usage_details(
    bound_ui_settings, overview_session, stats_history, language, width,
):
    """Keep table cells aligned and selected usage details inside the content grid"""
    bound_ui_settings.set_value(key="language", value=language)
    session, catalog = overview_session
    snap = collect(session=session, catalog=catalog)
    turns = _section_turns(snap=snap, width=width, selected=0)
    history = _section_history(width=width, selected=0, period=7, stats=stats_history)

    for body in (turns, history):
        lines = [*body.head, *(styled for _plain, styled in body.rows), *body.foot]
        assert all(cell_width(s=line) <= width for line in lines)
        assert all("\n" not in plain for plain, _styled in body.rows)
        assert tr(key="stats.col_cost") in strip_ansi(s=body.head[-1])

    assert "↑500" in "\n".join(turns.foot)
    assert tr(key="stats.turn_replies", n=1) in "\n".join(turns.foot)
    assert not any(tr(key="stats.metric_subagents") in line for line in history.head)
    assert len(history.rows) == 17

    if width < 60:
        assert "model-01" in history.rows[0][0]
        assert "model-02" in history.rows[1][0]


@pytest.mark.parametrize("section_index", [1, 2])
@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("width,budget", [(44, 16), (60, 12), (100, 10), (160, 24)])
def test_stats_tabs_scroll_and_change_history_period_within_viewport(
    bound_ui_settings, overview_session, stats_history,
    section_index, language, width, budget,
):
    """Exercise framed tabs, scrolling, period changes and resizing through the overlay"""
    bound_ui_settings.set_value(key="language", value=language)
    session, catalog = overview_session
    queries = []

    def get_statistics(*, days):
        """Track persisted history period requests"""
        queries.append(days)
        return stats_history

    overlay = StatsOverlay(
        session=session, sessions=SimpleNamespace(get_statistics=get_statistics),
        catalog=catalog, diagnostics=Mock(),
    )
    overlay.snap.turns = [
        replace(overlay.snap.turns[0], num=index + 1, prompt=f"Task {index + 1}\nContinue")
        for index in range(30)
    ]
    overlay.section = section_index
    overlay.shell = SimpleNamespace(overlay_budget=lambda: budget)
    rendered = strip_ansi(s=overlay.render(width=width))
    lines = rendered.splitlines()
    assert len(lines) <= budget
    assert all(cell_width(s=line) < width for line in lines)
    assert tr(key="stats.min_height") not in rendered
    assert tr(key="stats.tab_session") in lines[1]
    assert tr(key="stats.tab_turns") in lines[1]
    assert tr(key="stats.tab_history") in lines[1]
    assert tr(key="stats.col_cost") in rendered
    overlay.handle_key(key="end", event=None)
    rendered = strip_ansi(s=overlay.render(width=width))
    name = ("session", "turns", "history")[section_index]
    expected_last = 16

    if section_index == 1:
        expected_last = 29

    assert overlay.sel[name] == expected_last
    assert len(rendered.splitlines()) <= budget

    if section_index == 1:
        assert "Task 30 Continue" in rendered
    else:
        overlay.handle_key(key="p", event=None)
        rendered = strip_ansi(s=overlay.render(width=width))
        assert overlay.period == 1
        assert overlay.sel[name] == 0
        assert queries == [None, 1]
        assert tr(key="stats.last_n_days", n=1) in rendered


@pytest.mark.parametrize("section_index", [1, 2])
def test_stats_tabs_render_empty_and_insufficient_viewports(overview_session, section_index):
    """Keep empty tabs framed and explain terminal limits rather than crop a table"""
    session, catalog = overview_session
    overlay = StatsOverlay(
        session=session, sessions=SimpleNamespace(get_statistics=lambda *, days: {}),
        catalog=catalog, diagnostics=Mock(),
    )
    overlay.section = section_index
    overlay.snap.turns = []
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 20)
    rendered = strip_ansi(s=overlay.render(width=100))
    assert tr(key="stats.no_data") in rendered
    assert tr(key="stats.overview_min_width", n=44) in strip_ansi(s=overlay.render(width=40))
    overlay.shell = SimpleNamespace(overlay_budget=lambda: 3)
    assert strip_ansi(s=overlay.render(width=100)) == tr(key="stats.min_height")


def test_history_without_charges_omits_cost_share(stats_history):
    """Avoid presenting an invented cost distribution for free model usage"""
    stats_history["total_cost"] = 0
    stats_history["subagents_by_model"]["model-00"]["cost"] = 0

    for values in stats_history["by_model"].values():
        values["cost"] = 0

    body = _section_history(width=84, selected=0, period=None, stats=stats_history)
    assert tr(key="stats.col_share") not in strip_ansi(s=body.head[-1])
    assert not any("%" in plain for plain, _styled in body.rows)
