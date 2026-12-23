use super::runtime::catalog::{AsyncHandler, McpMetadata, RegisteredTool, ToolHandler};
use crate::core::models::{
    mode::AgentMode,
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolCall, ToolDescriptor, ToolPolicy},
};
use serde_json::json;
use std::collections::{BTreeMap, HashSet};
use unicode_casefold::UnicodeCaseFold;
pub const MCP_SEARCH_NAME: &str = "mcp_search";

/// A registered remote tool and its owning MCP server.
#[derive(Clone)]
pub struct MCPToolRegistration {
    pub tool: RegisteredTool,
    pub server_id: String,
    pub server_description: String,
}
impl MCPToolRegistration {
    pub fn from_tool(tool: RegisteredTool) -> Option<Self> {
        let metadata = tool.mcp.clone()?;
        Some(Self {
            tool,
            server_id: metadata.server_id,
            server_description: metadata.server_description,
        })
    }
}
impl From<MCPToolRegistration> for RegisteredTool {
    fn from(entry: MCPToolRegistration) -> Self {
        let mut tool = entry.tool;
        tool.mcp = Some(McpMetadata {
            server_id: entry.server_id,
            server_description: entry.server_description,
        });
        tool
    }
}
fn _words(text: &str) -> Vec<String> {
    text.case_fold()
        .map(|c| if c.is_alphanumeric() { c } else { ' ' })
        .collect::<String>()
        .split_whitespace()
        .map(str::to_owned)
        .collect()
}
pub fn ranked_matches(
    tools: &[MCPToolRegistration],
    query: &str,
    server: Option<&str>,
) -> Vec<String> {
    let query = query.trim().case_fold().collect::<String>();
    let query_words = _words(&query);
    let terms: HashSet<_> = query_words.iter().cloned().collect();
    let mut ranked = Vec::new();
    for tool in tools {
        if server.is_some_and(|s| tool.server_id != s) {
            continue;
        }
        let descriptor = &tool.tool.descriptor;
        let name = descriptor
            .name
            .strip_prefix(&format!("mcp__{}__", tool.server_id))
            .unwrap_or(&descriptor.name)
            .case_fold()
            .collect::<String>();
        let name_words = _words(&name);
        let exact = if query == descriptor.name.case_fold().collect::<String>() {
            2
        } else if query == name || !query_words.is_empty() && query_words == name_words {
            1
        } else {
            0
        };
        let name_hits = terms
            .intersection(&name_words.into_iter().collect())
            .cloned()
            .collect::<HashSet<_>>();
        let description = _words(&descriptor.description)
            .into_iter()
            .collect::<HashSet<_>>();
        let hits = terms
            .difference(&name_hits)
            .filter(|s| description.contains(*s))
            .count();
        let score = 3 * name_hits.len() + hits;
        if exact != 0 || score != 0 {
            ranked.push((-exact, std::cmp::Reverse(score), descriptor.name.clone()));
        }
    }
    ranked.sort();
    ranked
        .into_iter()
        .take(5)
        .map(|(_, _, name)| name)
        .collect()
}
pub fn server_summaries(tools: &[MCPToolRegistration]) -> Vec<String> {
    summarize_servers(
        tools
            .iter()
            .map(|item| (&item.server_id, &item.server_description)),
    )
}
pub(super) fn summarize_servers<'a>(
    servers: impl Iterator<Item = (&'a String, &'a String)>,
) -> Vec<String> {
    let servers = servers.collect::<BTreeMap<_, _>>();
    servers
        .into_iter()
        .map(|(id, description)| {
            let words = description.split_whitespace().collect::<Vec<_>>().join(" ");
            let mut summary = words.split(". ").next().unwrap_or_default().to_owned();
            if summary.chars().count() > 180 {
                summary = format!(
                    "{}…",
                    summary.chars().take(180).collect::<String>().trim_end()
                )
            }
            if summary.is_empty() {
                id.to_owned()
            } else {
                format!("{id}: {summary}")
            }
        })
        .collect()
}
fn _assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            ..Default::default()
        },
        operation: call.tool_name.clone(),
        parameters: call.args.clone(),
        ..Default::default()
    }
}
pub fn create_mcp_search_tool(handler: AsyncHandler) -> RegisteredTool {
    let descriptor=ToolDescriptor{
        name:MCP_SEARCH_NAME.into(),description:"Find an MCP tool before calling it. Matches are available as native tools starting with the next model request".into(),
        input_schema:json!({"type":"object","properties":{
            "query":{"type":"string","description":"Exact tool name or short English keywords"},
            "server":{"type":"string","description":"Exact server ID to search"}},"required":["query"],"additionalProperties":false}).as_object().unwrap().clone(),
        nonblank_arguments:vec!["query".into(),"server".into()],
        policy:ToolPolicy{allowed_modes:HashSet::from([AgentMode::AGENT,AgentMode::SWARM]),scheduling:"serial".into(),stream_phase:"inline".into(),read_only:true,always_enabled:true,..Default::default()},
        category:"mcp".into(),..Default::default()
    };
    let mut tool = RegisteredTool::new(descriptor, ToolHandler::Async(handler), _assess_permission);
    tool.permission_required = false;
    tool.requires_unrestricted_filesystem = true;
    tool
}
