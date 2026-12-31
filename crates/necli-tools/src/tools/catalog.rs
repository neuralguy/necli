use super::{
    mcp_search::{
        create_mcp_search_tool, ranked_matches, summarize_servers, MCPToolRegistration,
        MCP_SEARCH_NAME,
    },
    runtime::catalog::{RegisteredTool, ToolRegistry},
};
use crate::{
    application::sandbox::{SandboxMode, SandboxSettings},
    core::{
        models::{
            mode::AgentMode,
            tools::{ToolCall, ToolDescriptor, ToolResult},
        },
        ports::{settings::SettingsPort, tools::ToolCatalog},
    },
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{collections::HashSet, sync::Arc};

#[derive(Default)]
struct Discovery {
    pending: HashSet<String>,
    revealed: HashSet<String>,
}
/// Project canonical registrations into a private, turn-scoped catalog.
pub struct RegistryToolCatalog {
    pub registry: Arc<ToolRegistry>,
    pub settings: Arc<dyn SettingsPort>,
    turn_mode: Option<AgentMode>,
    discovery: Arc<Mutex<Discovery>>,
}
impl RegistryToolCatalog {
    pub fn new(
        registry: Arc<ToolRegistry>,
        settings: Arc<dyn SettingsPort>,
        turn_mode: Option<AgentMode>,
    ) -> Self {
        let discovery = Arc::<Mutex<Discovery>>::default();
        if let Some(mode) = turn_mode {
            let weak = Arc::downgrade(&registry);
            let settings = settings.clone();
            let discovery = discovery.clone();
            registry.register(create_mcp_search_tool(Arc::new(move |call, _| {
                let settings = settings.clone();
                let discovery = discovery.clone();
                let registry = weak.upgrade();
                Box::pin(async move {
                    let catalog = Self {
                        registry: registry.ok_or("Tool registry released")?,
                        settings,
                        discovery,
                        turn_mode,
                    };
                    catalog._search_mcp(&call, mode).await
                })
            })));
        }
        Self {
            registry,
            settings,
            turn_mode,
            discovery,
        }
    }
    pub fn is_enabled(&self, name: &str) -> bool {
        let Some(tool) = self.registry.get_shared(name) else {
            return false;
        };
        tool.descriptor.policy.always_enabled
            || !self
                .settings
                .get("disabled_tools", json!([]))
                .as_array()
                .is_some_and(|tools| tools.iter().any(|value| value == name))
    }
    pub fn available_descriptor(
        &self,
        tool: &RegisteredTool,
        mode: AgentMode,
    ) -> Option<ToolDescriptor> {
        if !tool.descriptor.policy.allowed_modes.contains(&mode) {
            return None;
        }
        self._project_descriptor(tool, mode)
    }
    pub fn _project_descriptor(
        &self,
        tool: &RegisteredTool,
        mode: AgentMode,
    ) -> Option<ToolDescriptor> {
        if tool.requires_unrestricted_filesystem
            && SandboxSettings::load(&*self.settings).ok()?.mode != SandboxMode::ALL
        {
            return None;
        }
        if tool.available.as_ref().is_some_and(|f| !f()) {
            return None;
        }
        let mut descriptor = tool.descriptor.clone();
        if let Some(schema) = &tool.mode_schema {
            descriptor.input_schema = schema(mode.value())
        }
        Some(descriptor)
    }
    fn _available_tools(
        &self,
        tools: impl IntoIterator<Item = Arc<RegisteredTool>>,
        mode: AgentMode,
    ) -> Vec<(Arc<RegisteredTool>, ToolDescriptor)> {
        let disabled = self.settings.get("disabled_tools", json!([]));
        tools
            .into_iter()
            .filter_map(|tool| {
                if !tool.descriptor.policy.always_enabled
                    && disabled
                        .as_array()
                        .is_some_and(|values| values.iter().any(|v| v == &tool.descriptor.name))
                {
                    return None;
                }
                let descriptor = self.available_descriptor(&tool, mode)?;
                Some((tool, descriptor))
            })
            .collect()
    }
    fn _searchable_mcp(&self, mode: AgentMode) -> Vec<MCPToolRegistration> {
        self._available_tools(
            self.registry
                .snapshot()
                .into_iter()
                .filter(|tool| tool.mcp.is_some()),
            mode,
        )
        .into_iter()
        .filter_map(|(tool, _)| MCPToolRegistration::from_tool(Arc::unwrap_or_clone(tool)))
        .collect()
    }
    pub async fn _search_mcp(
        &self,
        call: &ToolCall,
        mode: AgentMode,
    ) -> Result<ToolResult, String> {
        let names = ranked_matches(
            &self._searchable_mcp(mode),
            call.args
                .get("query")
                .and_then(Value::as_str)
                .ok_or("missing query")?,
            call.args.get("server").and_then(Value::as_str),
        );
        self.discovery.lock().pending.extend(names.iter().cloned());
        let output = if names.is_empty() {
            "No MCP tools matched. Try a shorter query or a different server ID".into()
        } else {
            format!("Matched MCP tools:\n{}", names.join("\n"))
        };
        Ok(ToolResult {
            name: call.tool_name.clone(),
            status: "ok".into(),
            output,
            command: call.command.clone(),
            ..Default::default()
        })
    }
    fn _is_visible(&self, tool: &RegisteredTool, searching: bool) -> bool {
        let name = &tool.descriptor.name;
        if name == MCP_SEARCH_NAME {
            return searching;
        }
        !searching || tool.mcp.is_none() || self.discovery.lock().revealed.contains(name)
    }
    pub fn is_visible(&self, tool: &RegisteredTool, mode: AgentMode) -> bool {
        if self.turn_mode.is_none() || tool.mcp.is_none() && tool.descriptor.name != MCP_SEARCH_NAME
        {
            return true;
        }
        let searching = self
            ._searchable_mcp(mode)
            .into_iter()
            .map(|t| t.server_id)
            .collect::<HashSet<_>>()
            .len()
            > 1;
        self._is_visible(tool, searching)
    }
    fn _visible_descriptors(&self, mode: AgentMode, exclude: Option<&str>) -> Vec<ToolDescriptor> {
        let registrations = self
            .registry
            .snapshot()
            .into_iter()
            .filter(|t| Some(t.descriptor.name.as_str()) != exclude);
        let tools = self._available_tools(registrations, mode);
        let summaries = if self.turn_mode.is_some() {
            summarize_servers(tools.iter().filter_map(|(tool, _)| {
                let info = tool.mcp.as_ref()?;
                Some((&info.server_id, &info.server_description))
            }))
        } else {
            Vec::new()
        };
        let searching = summaries.len() > 1;
        tools
            .into_iter()
            .filter_map(|(tool, mut descriptor)| {
                if !self._is_visible(&tool, searching) {
                    return None;
                }
                if descriptor.name == MCP_SEARCH_NAME {
                    descriptor.description.push_str(&format!(
                        "\n\nAvailable MCP servers:\n{}",
                        summaries.join("\n")
                    ))
                }
                Some(descriptor)
            })
            .collect()
    }
    pub fn available_names(&self, mode: AgentMode, exclude: Option<&str>) -> Vec<String> {
        self._visible_descriptors(mode, exclude)
            .into_iter()
            .map(|d| d.name)
            .collect()
    }
}
impl ToolCatalog for RegistryToolCatalog {
    fn requires_permission(&self, name: &str) -> bool {
        self.registry
            .get_shared(name)
            .is_some_and(|tool| tool.permission_required)
    }
    fn get(&self, name: &str) -> Option<ToolDescriptor> {
        Some(self.registry.get_shared(name)?.descriptor.clone())
    }
    fn all_descriptors(&self) -> Vec<ToolDescriptor> {
        self.registry.all_descriptors()
    }
    fn descriptors(&self, mode: AgentMode) -> Vec<ToolDescriptor> {
        {
            let mut state = self.discovery.lock();
            let pending = std::mem::take(&mut state.pending);
            state.revealed.extend(pending);
        }
        self._visible_descriptors(mode, None)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::infrastructure::{configuration::settings::SettingsAdapter, tools::finish::TOOL};
    #[tokio::test]
    async fn mcp_discovery_releases_only_at_request_boundary() {
        let registry = Arc::new(ToolRegistry::new());
        for (id, name) in [("a", "report"), ("b", "archive")] {
            let mut tool = (*TOOL).clone();
            tool.descriptor.name = format!("mcp__{id}__{name}");
            tool.descriptor.description.clear();
            registry.register(
                MCPToolRegistration {
                    tool,
                    server_id: id.into(),
                    server_description: "First. Second.".into(),
                }
                .into(),
            );
        }
        let mode = AgentMode::AGENT;
        let settings = SettingsAdapter::new(Some(
            json!({"disabled_tools":[],"sandbox_mode":"all"})
                .as_object()
                .unwrap()
                .clone(),
        ));
        let catalog = RegistryToolCatalog::new(registry.clone(), Arc::new(settings), Some(mode));
        assert_eq!(catalog.available_names(mode, None), ["mcp_search"]);
        let search = registry.get("mcp_search").unwrap();
        let call = ToolCall {
            tool_name: "mcp_search".into(),
            args: json!({"query":"report"}).as_object().unwrap().clone(),
            ..Default::default()
        };
        let result = search.handler.invoke(call, None).await.unwrap();
        assert_eq!(result.output, "Matched MCP tools:\nmcp__a__report");
        assert_eq!(catalog.available_names(mode, None), ["mcp_search"]);
        assert_eq!(catalog.descriptors(mode).len(), 2);
        assert_eq!(
            catalog.available_names(mode, None),
            ["mcp__a__report", "mcp_search"]
        );
        assert_eq!(registry.copy().generation(), registry.generation());
    }
}
