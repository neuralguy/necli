from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from necli.core.models.providers import ModelConfigurationView
from necli.core.models.usage import input_cost_with_cache
from necli.infrastructure.providers.pricing import FrontendModelStatistics
from necli.interfaces.cli.commands.menus.stats import (
    StatsOverlay,
    _msg_cost,
    collect,
    stats_interactive,
)


def make_catalog(provider_id: str, window: int, price: float):
    model = ModelConfigurationView(
        provider_id=provider_id,
        model_id="shared",
        display_name="Shared Model",
        context_window=window,
        input_price=price,
        output_price=price * 4,
    )
    provider = SimpleNamespace(descriptor=SimpleNamespace(id=provider_id), models=(model,))
    return FrontendModelStatistics(
        providers=SimpleNamespace(list_providers=lambda: (provider,)),
        settings=SimpleNamespace(get=lambda *, key, default=None: provider_id),
    )


def make_session():
    return SimpleNamespace(
        title="Test",
        id="test",
        last_model="shared",
        context_tokens=1500,
        messages=[],
        compressions=[],
        assistant_usage=lambda: iter(()),
        total_cost=0.0,
        subagent_cost=0.0,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        updated_at=10.0,
        created_at=0.0,
    )


def test_independent_model_metadata_for_two_frontends():
    a = make_catalog("alpha", 8192, 2.0)
    b = make_catalog("beta", 32768, 7.0)
    assert a.get_context_limit(model="shared") == 8192
    assert b.get_context_limit(model="shared") == 32768
    assert a.get_pricing(model="shared") == (2.0, 8.0)
    assert b.get_pricing(model="shared") == (7.0, 28.0)
    assert collect(session=make_session(), catalog=a).context_limit == 8192
    assert collect(session=make_session(), catalog=b).context_limit == 32768
    assert a.get_pricing(model="shared") == (2.0, 8.0)


def test_turn_cache_cost_uses_selected_catalog_and_shared_accounting_formula():
    msg = SimpleNamespace(usage={"cache_creation": 20, "cache_read": 40})
    left = make_catalog("alpha", 8192, 1.0)
    right = make_catalog("beta", 8192, 5.0)
    kwargs = dict(msg=msg, model="shared", input_tokens=100, output_tokens=15, usage=msg.usage)
    result_left = _msg_cost(**kwargs, catalog=left)
    result_right = _msg_cost(**kwargs, catalog=right)
    assert (
        result_left
        == input_cost_with_cache(100, 1.0, cache_creation_tokens=20, cache_read_tokens=40)
        + 15 * 4 / 1_000_000
    )
    assert result_right == result_left * 5


def test_stats_screen_receives_shell_metadata_and_diagnostics_explicitly():
    catalog = make_catalog("alpha", 8192, 1.0)
    shell = SimpleNamespace(run_overlay=AsyncMock())
    sessions = SimpleNamespace(get_statistics=lambda *, days: {})
    diagnostics = Mock()
    asyncio.run(
        stats_interactive(
            session=make_session(),
            sessions=sessions,
            catalog=catalog,
            diagnostics=diagnostics,
            shell=shell,
        )
    )
    overlay = shell.run_overlay.await_args.kwargs["overlay"]
    assert isinstance(overlay, StatsOverlay)
    assert overlay.snap.context_limit == 8192
    assert overlay._diagnostics is diagnostics


def test_stats_failure_reports_to_own_diagnostics_sink():
    catalog = make_catalog("alpha", 8192, 1.0)

    def fail(*, days):
        raise RuntimeError("statistics unavailable")

    sink_a, sink_b = Mock(), Mock()
    services = SimpleNamespace(get_statistics=fail)
    a = StatsOverlay(session=make_session(), sessions=services, catalog=catalog, diagnostics=sink_a)
    b = StatsOverlay(session=make_session(), sessions=services, catalog=catalog, diagnostics=sink_b)
    assert a._stats() == {}
    sink_a.record.assert_called_once()
    sink_b.record.assert_not_called()
    assert b._stats() == {}
    sink_b.record.assert_called_once()
