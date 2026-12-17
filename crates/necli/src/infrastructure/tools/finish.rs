use crate::core::models::{
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolCall, ToolResult},
};
pub fn execute_finish(call: &ToolCall) -> ToolResult {
    ToolResult {
        name: "finish".into(),
        status: "ok".into(),
        output: call
            .args
            .get("text")
            .and_then(|v| v.as_str())
            .unwrap_or_default()
            .into(),
        command: call.command.clone(),
        full_content: true,
        ..Default::default()
    }
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Ends the current turn".into()],
        },
        operation: call.tool_name.clone(),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"finish".into(),
description:"End the current turn or yield to pending background work".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "text": {
      "type": "string",
      "description": "Optional final answer or waiting message shown to the user. Omit to keep the answer already shown without repeating it"
    }
  },
  "required": [],
  "additionalProperties": false
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream",
  "read_only": true,
  "allowed_roles": [
    "scout",
    "implement",
    "verify",
    "merge"
  ],
  "always_enabled": true
}"###).expect("Invalid built-in policy"),
category:"control".into(),..Default::default()};
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::plain(execute_finish),
        assess_permission,
    );
    tool.permission_required = false;
    tool
});
