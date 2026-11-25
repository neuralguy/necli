from types import SimpleNamespace

from necli.interfaces.telegram.status import format_status, mode_view


def test_status_reads_runtime_and_telegram_projection(monkeypatch):
    """Verify status presentation reads its runtime and Telegram projection"""
    runtime = SimpleNamespace(
        session=SimpleNamespace(context_tokens=10, message_count=2, total_cost=0.01),
        model_label="sample-model",
        working_directory="/tmp",
        mode="planning",
    )
    projection = SimpleNamespace(working=None)

    runtime.agent_run = SimpleNamespace(
        model=SimpleNamespace(provider_id="provider", model_id="sample-model")
    )
    providers = SimpleNamespace(get_provider=lambda *, provider_id: None)
    services = SimpleNamespace(runtime=runtime, providers=providers)
    bridge = SimpleNamespace(agent_busy=False)
    localization = SimpleNamespace(t=lambda *, key, **kwargs: key)
    text = format_status(
        services=services, bridge=bridge, projection=projection, localization=localization
    )

    assert "planning" in text
    assert "sample-model" in text
    assert "/tmp" in text


def test_mode_view_uses_runtime_mode():
    """Verify mode controls mark the runtime's current mode"""
    localization = SimpleNamespace(t=lambda *, key, **kwargs: key)
    text, _ = mode_view(runtime=SimpleNamespace(mode="planning"), localization=localization)

    assert "● 🧠 <b>planning</b>" in text
