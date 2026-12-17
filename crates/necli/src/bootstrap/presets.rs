use crate::{
    application::presets::service::AgentPresetService,
    core::ports::workspace::AgentPresetRepository,
    infrastructure::presets::filesystem::FilesystemAgentPresetRepository,
};
use std::sync::Arc;

pub fn create_preset_repository() -> Arc<dyn AgentPresetRepository> {
    Arc::new(FilesystemAgentPresetRepository::new(None))
}

pub fn create_preset_service() -> AgentPresetService {
    AgentPresetService::new(create_preset_repository())
}
