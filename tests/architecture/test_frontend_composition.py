from types import SimpleNamespace


def test_frontend_runtime_uses_supplied_session_service_and_invalidation():
    """Wire the supplied session service and model invalidation callback"""
    from necli.bootstrap.frontend import create_frontend_runtime

    run = SimpleNamespace(session_service=object())
    invalidated = []

    def callback():
        """Record model invalidation"""
        invalidated.append(True)

    runtime, sessions = create_frontend_runtime(
        agent_run=run,
        session_service=run.session_service,
        invalidate_model_callback=callback,
    )
    assert runtime.agent_run is run
    assert sessions.session_service is run.session_service
    runtime.invalidate_model()
    assert invalidated == [True]
    assert sessions.invalidate_model_callback is callback


def test_frontend_runtime_requires_session_service_and_invalidation_callback():
    """Require the frontend runtime dependencies"""
    import pytest

    from necli.bootstrap.frontend import create_frontend_runtime

    with pytest.raises(TypeError):
        create_frontend_runtime(agent_run=object())


def test_container_wires_frontend_services_to_supplied_dependencies():
    """Compose frontend services with the supplied dependencies"""
    from necli.application.frontend.dependencies import FrontendServices
    from necli.bootstrap.container import ApplicationContainer

    container = object.__new__(ApplicationContainer)
    background = object()
    container.session_service = object()
    diagnostics = object()
    container.runtime = SimpleNamespace(background=background, diagnostics=diagnostics)
    providers, tools, integrations, settings, agent_run = (object() for _ in range(5))
    events = []

    services = container.frontend_services(
        agent_run=agent_run,
        providers=providers,
        tools=tools,
        integrations=integrations,
        settings=settings,
        invalidate_model_callback=lambda: events.append("invalidated"),
    )

    assert isinstance(services, FrontendServices)
    assert services.providers is providers
    assert services.tools is tools
    assert services.integrations is integrations
    assert services.settings is settings
    assert services.background is background
    assert services.diagnostics is diagnostics
    assert services.sessions.session_service is container.session_service
    assert services.runtime.agent_run is agent_run
    services.runtime.invalidate_model()
    assert events == ["invalidated"]
    assert services.create_agent_run.__self__ is container
