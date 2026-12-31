use crate::application::{
    frontend::{
        contracts::{
            FrontendAgentRun, InvalidateModelCallback, ModeChangedCallback, ModelChangedCallback,
        },
        dependencies::FrontendServices,
        runtime::FrontendRuntimeService,
        session_service::FrontendSessionService,
    },
    sessions::service::SessionService,
    tools::service::ToolService,
};
use crate::{composition::RuntimeComposition, integrations::RuntimeIntegrationService};
use necli_infra::configuration::{lsp::LspConfig, mcp::McpConfig};
use necli_tools::integrations::runtime::IntegrationRuntime;
use std::sync::Arc;

/// Bind a run to its existing session owner and model-cache invalidation.
pub fn create_frontend_runtime(
    agent_run: Arc<dyn FrontendAgentRun>,
    session_service: SessionService,
    invalidate_model_callback: InvalidateModelCallback,
    on_model_changed: Option<ModelChangedCallback>,
    on_mode_changed: Option<ModeChangedCallback>,
) -> (FrontendRuntimeService, FrontendSessionService) {
    let runtime = FrontendRuntimeService::new(
        agent_run,
        on_model_changed,
        on_mode_changed,
        Some(invalidate_model_callback.clone()),
    );
    let sessions = FrontendSessionService::new(session_service, Some(invalidate_model_callback));
    (runtime, sessions)
}

pub type RuntimeServices = FrontendServices<IntegrationRuntime, McpConfig, LspConfig>;

impl RuntimeComposition {
    pub fn frontend_services(
        &self,
        run: Arc<dyn FrontendAgentRun>,
        integrations: Arc<RuntimeIntegrationService>,
        on_mode_changed: Option<ModeChangedCallback>,
    ) -> Arc<RuntimeServices> {
        let registry = self.provider_bundle.registry.clone();
        Arc::new(self.container.frontend_services(
            run,
            self.provider_bundle.providers.clone(),
            Arc::new(ToolService::new(
                self.container.runtime.tool_catalog.clone(),
                self.settings.clone(),
            )),
            integrations,
            self.settings.clone(),
            Some(self.permissions.clone()),
            Arc::new(move || registry.invalidate_provider_instances()),
            None,
            on_mode_changed,
        ))
    }
}
