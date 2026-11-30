from __future__ import annotations

from dataclasses import dataclass

from necli.application.frontend.contracts import AgentRunFactory
from necli.application.frontend.contracts import FrontendAgentRun as FrontendAgentRun
from necli.application.frontend.contracts import ModeChangedCallback as ModeChangedCallback
from necli.application.frontend.contracts import ModelChangedCallback as ModelChangedCallback
from necli.application.frontend.runtime import FrontendRuntimeService
from necli.application.frontend.session_service import FrontendSessionService
from necli.application.integrations.service import IntegrationService
from necli.application.presets.service import AgentPresetService
from necli.application.providers.service import ProviderService
from necli.application.tools.service import ToolService
from necli.core.ports.background import BackgroundManager
from necli.core.ports.diagnostics import DiagnosticSink
from necli.core.ports.frontend_settings import PermissionSettings, PinnedSessions
from necli.core.ports.git import GitRepository
from necli.core.ports.plugins import PluginManager
from necli.core.ports.pricing import ModelStatisticsCatalog
from necli.core.ports.settings import SettingsPort


@dataclass(frozen=True, slots=True, kw_only=True)
class FrontendServices:
    """Hold shared frontend application services and neutral ports"""

    providers: ProviderService
    model_stats: ModelStatisticsCatalog
    diagnostics: DiagnosticSink
    git: GitRepository
    tools: ToolService
    sessions: FrontendSessionService
    runtime: FrontendRuntimeService
    integrations: IntegrationService
    settings: SettingsPort
    background: BackgroundManager
    create_agent_run: AgentRunFactory
    pinned: PinnedSessions | None = None
    permissions: PermissionSettings | None = None
    presets: AgentPresetService | None = None
    plugins: PluginManager | None = None
