import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from necli.application.conversation import ApiSession
from necli.application.model_routes import ModelRouteResolver
from necli.application.frontend.maintenance import FrontendMaintenanceService
from necli.application.integrations.service import IntegrationService
from necli.application.providers.service import ProviderService
from necli.application.tools.service import ToolService
from necli.interfaces.cli.commands.helpers import _resolve_or_exit
from necli.interfaces.cli.commands.terminal_state import InteractiveState
from necli.interfaces.cli.commands.slash_handler import _apply_compression
from necli.interfaces.cli.commands.onboarding import _ensure_default_provider, needs_onboarding, run_onboarding_async
from necli.interfaces.cli.commands.permission_policy import ConfigPermissionPolicy
from necli.core.ports.permission import PermissionPolicy
from necli.interfaces.cli.commands.poll_interaction import TerminalInteractionPort
from necli.bootstrap.container import ApplicationContainer
from necli.bootstrap.model_selection import default_model
from necli.application.agent.interactive_lifecycle import LiveDelivery
from necli.application.agent.interactive_services import recorded_continuation
from necli.application.agent.main_lifecycle import start_working_round
from necli.application.history_mapper import restore_api_session_history
from necli.core.ports.settings import SettingsPort
from necli.core.ports.onboarding import OnboardingUi
from necli.resources.prompts.session import COMPRESS_PROMPT
from necli.interfaces.shared.localization import Localization
from necli.interfaces.cli.ui.configuration.settings import UIConfig
from necli.interfaces.cli.ui.configuration.themes import t


@dataclass(frozen=True, slots=True, kw_only=True)
class TerminalBootstrap:
    """Startup-only collaborators owned by composition, not a runtime service locator."""

    container: ApplicationContainer
    providers: ProviderService
    tools: ToolService
    settings: SettingsPort
    integrations: IntegrationService
    make_api_session: Callable[..., ApiSession]
    model_routes: ModelRouteResolver | None = None
    invalidate_model_callback: Callable[[], None]
    recap_generator: Callable[..., Awaitable[str]]
    compression_generator: Callable[..., Awaitable[tuple[str, str]]]
    # Optional actions are supplied by composition; no hidden global fallback.
    make_model_helpers: Callable[..., object] | None = None
    make_poke_tools: Callable[..., tuple] | None = None
    permissions: object = None
    confirmation: PermissionPolicy | None = None
    make_telegram_frontend: Callable[..., object] | None = None
    resolve_model: Callable[[str], str | None] | None = None
    list_models: Callable[[], list[str]] | None = None


def create_active_poke_runner(*, state, bootstrap: TerminalBootstrap, initial_session: ApiSession):
    """Bind /poke to the active model, never a stale startup ApiSession."""
    async def poke_current_model(*, question: str, context_block: str = "", event_sink=None):
        selected = getattr(state.agent_run, "model", None)
        provider_id = str(getattr(selected, "provider_id", "") or
                          bootstrap.settings.get(key="active_api", default="") or
                          initial_session.provider_id)
        model_id = str(getattr(selected, "model_id", "") or
                       bootstrap.settings.get(key="active_api_model", default="") or
                       initial_session.model_id)
        if not provider_id or not model_id:
            raise RuntimeError("No active API model is configured for /poke")
        session = bootstrap.make_api_session(provider_id=provider_id, model_id=model_id)
        helpers = bootstrap.make_model_helpers(session=session)
        if bootstrap.make_poke_tools is not None:
            catalog, executor = bootstrap.make_poke_tools(permission_policy=state.permission_policy, working_directory=state.workdir)
            helpers.configure_poke_tools(catalog=catalog, executor=executor, working_directory=state.workdir)
        return await helpers.poke(question=question, context_block=context_block, event_sink=event_sink)

    return poke_current_model


async def resolve_startup(*, model, workdir, api_provider, console, lifecycle, bootstrap: TerminalBootstrap, onboarding_ui: OnboardingUi):
    """Select provider, model, and working directory before shell startup"""
    lifecycle.initialize_data()
    settings = bootstrap.settings
    localize = Localization(settings=settings).t

    if api_provider:
        provider = bootstrap.providers.get_provider(provider_id=api_provider)

        if provider is None:
            console.print(f"[{t(role='error', settings=bootstrap.settings)}]{localize(key='boot.api_not_found', name=api_provider)}[/{t(role='error', settings=bootstrap.settings)}]")
            console.print(f"[dim]{localize(key='boot.add_via_api')}[/dim]")
            return None

        saved_model = ""

        if settings.get(key="active_api", default="") == api_provider:
            saved_model = settings.get(key="active_api_model", default="")

        if saved_model and any(item.model_id == saved_model for item in provider.models):
            api_model = saved_model
        else:
            api_model = provider.default_model

            if not api_model and provider.models:
                api_model = provider.models[0].model_id

        if not api_model:
            console.print(f"[{t(role='error', settings=bootstrap.settings)}]{localize(key='boot.no_models_for', name=api_provider)}[/{t(role='error', settings=bootstrap.settings)}]")
            return None

        settings.set_value(key="active_api", value=api_provider)
        settings.set_value(key="active_api_model", value=api_model)

    if needs_onboarding(settings=settings):
        await run_onboarding_async(providers=bootstrap.providers, settings=settings, ui=onboarding_ui)
    elif not settings.get(key="active_api", default=""):
        _ensure_default_provider(providers=bootstrap.providers, settings=settings)

    if bootstrap.resolve_model is None or bootstrap.list_models is None:
        raise RuntimeError("Terminal model catalog has not been composed")

    if model:
        model = _resolve_or_exit(
            name=model, settings=bootstrap.settings,
            resolve_model=bootstrap.resolve_model, list_models=bootstrap.list_models,
        )
    else:
        model = settings.get(key="model", default=default_model(settings=settings))
        resolved = bootstrap.resolve_model(model)

        if resolved:
            model = resolved
        else:
            model = default_model(settings=settings)

    return model, workdir or os.getcwd()


def bind_frontend_runtime(*, state: InteractiveState, bootstrap: TerminalBootstrap):
    """Bind presentation state to the owned application run and maintenance."""
    def model_changed(*, model_label):
        state.cur_model = model_label
        state.msg_num = state.session.message_count

    def mode_changed(*, mode):
        state.mode_state["mode"] = mode

        if state.prompt_input is not None:
            state.prompt_input.mode = mode

    services = bootstrap.container.frontend_services(
        agent_run=state.agent_run,
        providers=bootstrap.providers,
        tools=bootstrap.tools,
        integrations=bootstrap.integrations,
        settings=bootstrap.settings,
        permissions=bootstrap.permissions,
        invalidate_model_callback=bootstrap.invalidate_model_callback,
        on_model_changed=model_changed,
        on_mode_changed=mode_changed,
    )
    state.frontend_services = services
    state.frontend_runtime = services.runtime
    state.frontend_sessions = services.sessions
    state.projection.save_session = services.sessions.save
    state.frontend_maintenance = FrontendMaintenanceService(
        session_service=services.sessions,
        recap_generator=bootstrap.recap_generator,
        compression_generator=bootstrap.compression_generator,
        compression_prompt=COMPRESS_PROMPT,
    )
    return state.frontend_runtime


def compose_agent_run(*, state: InteractiveState, api_session: ApiSession, provider_id: str, model_id: str, bootstrap: TerminalBootstrap):
    """Create a run via the owned container and bind its typed frontend services."""
    ui_config = UIConfig(settings=bootstrap.settings)
    state.permission_policy = ConfigPermissionPolicy(
        permissions=bootstrap.permissions, confirmation=bootstrap.confirmation,
    )
    state.interaction_port = TerminalInteractionPort()
    state.agent_run = bootstrap.container.create_agent_run(
        provider_id=provider_id,
        model_id=model_id,
        display_name=state.cur_model,
        working_directory=state.workdir,
        mode=state.mode_state["mode"],
        session=state.session,
        api_session=api_session,
        permission_policy=state.permission_policy,
        subagent_max_concurrency=ui_config.get(path="subagent.max_concurrency", default=30),
        interaction_port=state.interaction_port,
        delivery=LiveDelivery(),
        continuation=recorded_continuation,
        working_round=start_working_round,
        background=True,
    )

    async def compress_history(*, text: str) -> str | None:
        """Save supplied context while preserving the in-flight native calls"""
        return await _apply_compression(
            state=state,
            compressed_text=text,
            model=state.agent_run.conversation.session.model_id,
            preserve_pending=True,
        )

    state.agent_run.context.history_compressor = compress_history
    state.lifecycle.attach_runtime(runtime=state.agent_run.runtime)
    state.projection.bind_diagnostics(diagnostics=state.agent_run.runtime.diagnostics)
    bind_frontend_runtime(state=state, bootstrap=bootstrap)
    return state.agent_run


def initialize_state(*, model, workdir, resume, console, lifecycle, bootstrap: TerminalBootstrap):
    """Create or restore the persisted session and composed terminal run"""
    localize = Localization(settings=bootstrap.settings).t

    if resume:
        session = bootstrap.container.session_service.load(session_id=resume)

        if session is None:
            console.print(f"[{t(role='error', settings=bootstrap.settings)}]{localize(key='boot.session_not_found', name=resume)}[/{t(role='error', settings=bootstrap.settings)}]")
            return None
    else:
        session = bootstrap.container.session_service.create(working_dir=workdir)

    state = InteractiveState(session=session, msg_num=session.message_count, cur_model=model, workdir=workdir)
    state._last_compress_round = session.compression_round_count
    provider_id = bootstrap.settings.get(key="active_api", default="")
    model_id = bootstrap.settings.get(key="active_api_model", default="")
    api_session = bootstrap.make_api_session(provider_id=provider_id, model_id=model_id)
    provider = bootstrap.providers.get_provider(provider_id=provider_id)

    if provider is not None and model_id:
        selected = next((item for item in provider.models if item.model_id == model_id), None)

        if selected is not None:
            state.cur_model = selected.display_name
        else:
            state.cur_model = model_id
    elif model_id:
        state.cur_model = model_id

    restored = 0

    if resume and session.message_count > 0:
        restored = restore_api_session_history(session=session, api_session=api_session)

    state.lifecycle = lifecycle
    state.api_session = api_session
    state.model_routes = bootstrap.model_routes
    state.make_api_session = bootstrap.make_api_session
    state.permissions = bootstrap.permissions
    compose_agent_run(state=state, api_session=api_session, provider_id=provider_id, model_id=model_id, bootstrap=bootstrap)
    if bootstrap.make_telegram_frontend is not None:
        frontend = bootstrap.make_telegram_frontend(
            services=state.frontend_services,
            diagnostics=state.agent_run.runtime.diagnostics,
        )
        state.telegram_frontend = frontend
        state.telegram_bridge = frontend.bridge
        frontend_can_switch = frontend.bridge.can_switch

        def can_switch_telegram() -> bool:
            """Reject switching while the terminal has active or queued submissions"""
            queue = getattr(state, "agent_queue", None)

            if queue is not None and queue.busy:
                return False

            return frontend_can_switch()

        frontend.bridge.can_switch = can_switch_telegram
        state.telegram_events = lambda: frontend.presenter
        state.telegram_interactions = frontend.interactions
    if bootstrap.make_model_helpers is not None:
        helpers = bootstrap.make_model_helpers(session=api_session)
        state.poke_answer = create_active_poke_runner(state=state, bootstrap=bootstrap, initial_session=api_session)
        state.insights_analyze = helpers.insights
    return state, restored
