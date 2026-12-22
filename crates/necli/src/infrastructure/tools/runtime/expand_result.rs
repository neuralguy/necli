use crate::core::{
    models::{
        effects::ResourceEffect,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolResult},
    },
    ports::result_cache::ResultCachePort,
};
use serde_json::json;
use std::sync::Arc;
pub fn execute_expand_tool_result(call: &ToolCall, cache: &dyn ResultCachePort) -> ToolResult {
    let id = call.args["id"].as_str().unwrap_or_default();
    let mut result = ToolResult {
        name: "expand_tool_result".into(),
        command: call.command.clone(),
        ..Default::default()
    };
    if let Some(output) = cache.get(id) {
        result.status = "ok".into();
        result.output = output;
        result.full_content = true;
        result.effects.push(ResourceEffect {
            kind: "read".into(),
            resource: id.into(),
            metadata: json!({"resource_type":"cache"})
                .as_object()
                .unwrap()
                .clone(),
            ..Default::default()
        });
    } else {
        result.status = "error".into();
        result.exit_code = 1;
        result.model_output = Some("Not cached. Run the source tool again".into());
        result.output = format!(
            "Tool result '{id}' was not found in the current cache. Run the source tool again"
        );
    }
    result
}
pub struct ExpandResultTool {
    pub cache: Arc<dyn ResultCachePort>,
}
impl ExpandResultTool {
    pub fn new(cache: Arc<dyn ResultCachePort>) -> Self {
        Self { cache }
    }
    pub fn execute(&self, call: &ToolCall) -> ToolResult {
        execute_expand_tool_result(call, &*self.cache)
    }
}
pub fn execute_unbound_expand_result(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires an injected cache",
        call.tool_name
    ))
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Reads a tool result from the current cache".into()],
        },
        operation: "expand_tool_result".into(),
        resources: vec![call.args["id"].as_str().unwrap_or_default().into()],
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"expand_tool_result".into(),
description:"Returns the full text of a previously truncated tool output. Use when you see the marker 'expand via call expand_tool_result {\"id\": \"...\"}' in a result and need the full text".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "id": {
      "type": "string",
      "minLength": 1,
      "description": "Identifier from the truncation marker"
    }
  },
  "required": [
    "id"
  ],
  "additionalProperties": false
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "swarm"
  ],
  "scheduling": "parallel_safe",
  "stream_phase": "inline",
  "read_only": true,
  "allowed_roles": [
    "implement",
    "verify"
  ]
}"###).expect("Invalid built-in policy"),
category:"context".into(),..Default::default()};
    RegisteredTool::new(
        descriptor,
        ToolHandler::sync(execute_unbound_expand_result),
        assess_permission,
    )
});
