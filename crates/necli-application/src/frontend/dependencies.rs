pub use super::contracts::{FrontendAgentRun, ModeChangedCallback, ModelChangedCallback};
use super::{
    contracts::AgentRunFactory, runtime::FrontendRuntimeService,
    session_service::FrontendSessionService,
};
use crate::{
    application::{
        integrations::service::IntegrationService, presets::service::AgentPresetService,
        providers::service::ProviderService, tools::service::ToolService,
    },
    core::ports::{
        background::BackgroundManager,
        diagnostics::DiagnosticSink,
        frontend_settings::{PermissionSettings, PinnedSessions},
        git::GitRepository,
        plugins::PluginManager,
        pricing::ModelStatisticsCatalog,
        settings::SettingsPort,
    },
};
use parking_lot::Mutex;
use std::sync::Arc;

pub struct FrontendServices<R, M, L> {
    pub providers: Arc<ProviderService>,
    pub model_stats: Arc<dyn ModelStatisticsCatalog>,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub git: Arc<dyn GitRepository>,
    pub tools: Arc<ToolService>,
    pub sessions: Arc<FrontendSessionService>,
    pub runtime: Arc<FrontendRuntimeService>,
    pub integrations: Arc<Mutex<IntegrationService<R, M, L>>>,
    pub settings: Arc<dyn SettingsPort>,
    pub background: Arc<dyn BackgroundManager>,
    pub create_agent_run: AgentRunFactory,
    pub pinned: Option<Arc<dyn PinnedSessions>>,
    pub permissions: Option<Arc<dyn PermissionSettings>>,
    pub presets: Option<Arc<AgentPresetService>>,
    pub plugins: Option<Arc<dyn PluginManager>>,
}
