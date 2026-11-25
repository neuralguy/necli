from types import SimpleNamespace

from necli.interfaces.telegram.status import format_status


def test_status_displays_runtime_mode_model_and_working_directory():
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
