use super::runtime::catalog::{RegisteredTool, ToolHandler, ToolRegistry};
use crate::core::models::{
    mode::AgentMode,
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolDescriptor, ToolPolicy, ToolResult},
};
use chrono::Utc;
use serde_json::json;
use std::{sync::Arc, time::Duration};
use tokio::time::Instant;

pub fn register(registry: &ToolRegistry, interrupted: impl Fn() -> bool + Send + Sync + 'static) {
    let interrupted = Arc::new(interrupted);
    for (name, description, properties, required) in [
        (
            "clock_curr_time",
            "Return the current UTC time",
            json!({}),
            json!([]),
        ),
        (
            "clock_sleep",
            "Wait for the requested duration or until interrupted and report elapsed time",
            json!({"duration_ms":{"type":"integer","minimum":1,"maximum":43200000}}),
            json!(["duration_ms"]),
        ),
    ] {
        let descriptor = ToolDescriptor {
            name: name.into(),
            description: description.into(),
            input_schema: json!({"type":"object","properties":properties,"required":required,"additionalProperties":false})
                .as_object().unwrap().clone(),
            policy: ToolPolicy {
                allowed_modes: [AgentMode::AGENT, AgentMode::PLANNING, AgentMode::SWARM].into(),
                scheduling: "serial".into(),
                stream_phase: "after_stream".into(),
                read_only: true,
                ..Default::default()
            },
            category: "control".into(),
            ..Default::default()
        };
        let interrupted = interrupted.clone();
        let handler = ToolHandler::Async(Arc::new(move |call, _| {
            let interrupted = interrupted.clone();
            Box::pin(async move {
                let mut result = json!({});
                if name == "clock_sleep" {
                    let duration = Duration::from_millis(
                        crate::core::models::usage::int_value(&call.args["duration_ms"])
                            .ok_or("Invalid duration_ms")? as u64,
                    );
                    let start = Instant::now();
                    while start.elapsed() < duration && !interrupted() {
                        let remaining = duration.saturating_sub(start.elapsed());
                        tokio::time::sleep(remaining.min(Duration::from_millis(250))).await;
                    }
                    result["elapsed_ms"] = json!(start.elapsed().as_millis());
                    result["interrupted"] = json!(start.elapsed() < duration);
                }
                result["current_time"] = Utc::now()
                    .format("%Y-%m-%d %H:%M:%S UTC")
                    .to_string()
                    .into();
                Ok(ToolResult {
                    name: name.into(),
                    command: call.command,
                    status: "ok".into(),
                    output: result.to_string(),
                    full_content: true,
                    ..Default::default()
                })
            })
        }));
        let mut tool = RegisteredTool::new(descriptor, handler, |call| PermissionRequest {
            operation: call.tool_name.clone(),
            risk: RiskAssessment {
                level: "read_only".into(),
                ..Default::default()
            },
            ..Default::default()
        });
        tool.permission_required = false;
        registry.register(tool);
    }
}
