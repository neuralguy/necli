use super::roles::validate_preset;
use crate::core::{models::workspace::AgentPreset, ports::workspace::AgentPresetRepository};
use std::sync::Arc;

#[derive(Clone)]
pub struct AgentPresetService {
    pub repository: Arc<dyn AgentPresetRepository>,
}
impl AgentPresetService {
    pub fn new(repository: Arc<dyn AgentPresetRepository>) -> Self {
        Self { repository }
    }
    pub fn list(&self) -> Result<Vec<AgentPreset>, String> {
        self.repository.list()
    }
    pub fn load(&self, name: &str) -> Result<Option<AgentPreset>, String> {
        self.repository.load(name)
    }
    #[allow(clippy::too_many_arguments)]
    pub fn create(
        &self,
        name: &str,
        description: &str,
        body: &str,
        model: Option<&str>,
        provider: Option<&str>,
        base: &str,
        effort: &str,
        tools: Option<Vec<String>>,
    ) -> Result<AgentPreset, String> {
        validate_preset(AgentPreset {
            name: name.into(),
            description: description.into(),
            body: body.into(),
            base: base.into(),
            model: model.map(str::to_owned),
            provider: provider.map(str::to_owned),
            ..Default::default()
        })?;
        self.repository.create(
            name,
            description,
            body,
            model,
            provider,
            base,
            effort,
            tools,
        )
    }
    pub fn configure(
        &self,
        name: &str,
        model: Option<&str>,
        effort: &str,
        tools: Option<Vec<String>>,
        provider: Option<&str>,
    ) -> Result<AgentPreset, String> {
        self.repository
            .configure(name, model, effort, tools, provider)
    }
    pub fn remove(&self, name: &str) -> Result<bool, String> {
        self.repository.remove(name)
    }
}
