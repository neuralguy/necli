use crate::core::models::{
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolCall, ToolResult},
};
/// Reject compression without a run-owned history service.
pub async fn execute_unbound(call: &ToolCall) -> ToolResult {
    ToolResult {
        name: call.tool_name.clone(),
        status: "error".into(),
        output: "History compression is unavailable for this run".into(),
        exit_code: 1,
        command: call.command.clone(),
        ..Default::default()
    }
}
/// Describe a conversation-only maintenance operation.
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            ..Default::default()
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
    let descriptor=ToolDescriptor{name:"compress_history".into(),
description:"Replace active history with a continuation summary and resume the task. Call separately between major stages when context is large. Use applicable sections in English:\n\n## Goal\n## State\n## Attached files\n## Rules / constraints\n## Completed changes\n## Diagnostics / validation\n## Current working tree\n## Context and preferences\n## Next\n## Pitfalls\n## Important reasoning preservation\n## Code snippets".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "text": {
      "type": "string",
      "description": "Complete continuation context replacing the active conversation"
    }
  },
  "required": [
    "text"
  ],
  "additionalProperties": false
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream"
}"###).expect("Invalid built-in policy"),
category:"control".into(),
nonblank_arguments:vec!["text".into()],..Default::default()};
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::Async(std::sync::Arc::new(|call, _| {
            Box::pin(async move { Ok(execute_unbound(&call).await) })
        })),
        assess_permission,
    );
    tool.permission_required = false;
    tool
});
