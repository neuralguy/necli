from dataclasses import dataclass, field

from necli.application.conversation import ApiSession
from necli.application.frontend.contracts import AgentRunFactory
from necli.application.frontend.dependencies import FrontendAgentRun, FrontendServices
from necli.application.permissions.policy import (
    AllowAllPermissionPolicy,
    ConfiguredPermissionPolicy,
)
from necli.application.providers.service import ProviderService
from necli.core.models.agent import ModelSelection
from necli.core.models.permission import PermissionDecision
from necli.core.models.providers import ProviderCommand
from necli.core.ports.events import EventSink
from necli.core.ports.frontend_settings import PermissionSettings
from necli.core.ports.interaction import UserInteractionPort
from necli.core.ports.settings import SettingsPort


@dataclass(frozen=True, slots=True, kw_only=True)
class HeadlessRunDependencies:
    """Only the services consumed by headless command and run creation."""

    providers: ProviderService
    settings: SettingsPort
    create_agent_run: AgentRunFactory
    settings_overrides: dict[str, object] = field(default_factory=dict)


class UnsupportedInteractionPort(UserInteractionPort):
    """Reject interactions that require interactive input"""

    async def poll(self, *, request):
        """Reject a poll where interactive input is unavailable"""
        raise RuntimeError("Poll interaction is unsupported in this interface")


class _DenyConfirmationPolicy:
    """Deny permission requests requiring user confirmation"""

    async def decide(self, *, request):
        """Return a denial for an unconfirmed request"""
        return PermissionDecision(allowed=False, reason=f"User denied execution of '{request.operation}' because permission confirmation is unavailable in headless mode")


def select_api_model(*, providers: ProviderService, provider_id: str, selection: ModelSelection) -> tuple[str, str | None]:
    """Select a valid model using explicit application state"""
    provider = providers.get_provider(provider_id=provider_id)

    if provider is None:
        return "", f"API provider not found: {provider_id}"

    if selection.model_id and any(model.model_id == selection.model_id for model in provider.models):
        return selection.model_id, None

    model_id = provider.default_model

    if not model_id and provider.models:
        model_id = provider.models[0].model_id

    if not model_id:
        return "", f"API provider has no models configured: {provider_id}"

    return model_id, None


def resolve_api_model_override(*, providers: ProviderService, provider_id: str, model_arg: str) -> str:
    """Resolve a run model override against one provider definition"""
    normalized = model_arg.strip()
    provider = providers.get_provider(provider_id=provider_id)

    if provider is None:
        return normalized

    info = next((model for model in provider.models if normalized in (model.model_id, model.display_name)), None)

    if info is not None:
        return info.model_id

    return normalized


def setup_ephemeral_provider(*, providers: ProviderService, base_url: str, api_key: str, model_id: str) -> ModelSelection:
    """Register a transient provider through the provider service"""
    provider_id = "__run_override__"
    providers.execute(command=ProviderCommand(provider_id=provider_id, action="ephemeral", values={
        "name": "run-override", "base_url": base_url, "api_format": "openai",
        "models": [{"id": model_id, "display_name": model_id}], "default_model": model_id,
        "api_key": api_key, "requires_auth": bool(api_key),
    }))
    return ModelSelection(provider_id=provider_id, model_id=model_id, display_name=model_id)


def apply_key_override(*, providers: ProviderService, selection: ModelSelection, api_key: str) -> str | None:
    """Override selected credentials in memory without persisting them"""
    provider = providers.get_provider(provider_id=selection.provider_id)

    if provider is None:
        return f"API provider not found: {selection.provider_id}"

    if not provider.descriptor.capabilities.accepts_api_key_override:
        return f"Stored key is missing for provider {selection.provider_id!r}, key override supports providers with API-key authentication"

    configuration = dict(provider.configuration)
    configuration.pop("id", None)
    configuration["provider_type"] = configuration.pop("type")
    configuration["api_key"] = api_key
    providers.execute(command=ProviderCommand(provider_id=selection.provider_id, action="ephemeral", values=configuration))
    return None


def configure_headless_model(*, services: HeadlessRunDependencies, selection: ModelSelection, api: str | None, base_url: str | None, model: str | None, api_key: str) -> ModelSelection:
    """Resolve model and transient credentials for unattended frontends"""
    if base_url:
        if not model or not model.strip():
            raise ValueError("--model is required with --base-url")

        return setup_ephemeral_provider(providers=services.providers, base_url=base_url, api_key=api_key, model_id=model.strip())

    provider_id = api or selection.provider_id

    if not provider_id:
        raise ValueError("No API provider selected. Configure a provider first or use --api")

    model_id, error = select_api_model(providers=services.providers, provider_id=provider_id, selection=selection)

    if error:
        raise ValueError(error)

    if model and model.strip():
        model_id = resolve_api_model_override(providers=services.providers, provider_id=provider_id, model_arg=model)

    selection = ModelSelection(provider_id=provider_id, model_id=model_id, display_name=model_id)

    if api_key:
        error = apply_key_override(providers=services.providers, selection=selection, api_key=api_key)

        if error:
            raise ValueError(error)

    return selection


def create_headless_run(*, services: HeadlessRunDependencies | FrontendServices, selection: ModelSelection, event_sink: EventSink, permissions: PermissionSettings, workdir: str, api_session: ApiSession | None = None, mode: str = "agent", allow_all: bool = False) -> FrontendAgentRun:
    """Create a run with composed infrastructure and headless interaction choices"""
    permission_policy = ConfiguredPermissionPolicy(
        decision_lookup=permissions.get_decision,
        confirmation_policy=_DenyConfirmationPolicy(),
    )

    if allow_all:
        permission_policy = AllowAllPermissionPolicy()

    return services.create_agent_run(
        provider_id=selection.provider_id,
        model_id=selection.model_id,
        display_name=selection.display_name or selection.model_id,
        working_directory=workdir,
        mode=mode,
        api_session=api_session,
        event_sink=event_sink,
        permission_policy=permission_policy,
        subagent_max_concurrency=services.settings.get(key="subagent.max_concurrency", default=30),
        interaction_port=UnsupportedInteractionPort(),
    )
