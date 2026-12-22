use super::runtime::background::monotonic;
use crate::{
    application::agent::subagents::activity::SubagentActivity,
    core::{
        models::{
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolResult},
        },
        ports::background::BackgroundProcessControl,
    },
};
use serde_json::{json, Value};
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};
pub struct TasksTool {
    pub background: Arc<dyn BackgroundProcessControl>,
    pub subagents: Arc<SubagentActivity>,
}
impl TasksTool {
    pub fn new(
        background: Arc<dyn BackgroundProcessControl>,
        subagents: Arc<SubagentActivity>,
    ) -> Self {
        Self {
            background,
            subagents,
        }
    }
    pub async fn execute(&self, call: &ToolCall) -> Result<ToolResult, String> {
        self.execute_with_clock(call, || {
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs_f64()
        })
        .await
    }
    pub async fn execute_with_clock(
        &self,
        call: &ToolCall,
        clock: impl Fn() -> f64,
    ) -> Result<ToolResult, String> {
        let identifier = call.args.get("id").and_then(Value::as_str);
        let mut cancellation = None;
        let error = |output: String| ToolResult {
            name: "tasks".into(),
            status: "error".into(),
            output,
            exit_code: 1,
            command: call.command.clone(),
            ..Default::default()
        };
        if call.args.get("action").and_then(Value::as_str) == Some("cancel") {
            let worker_index = call.args.get("worker_index").and_then(Value::as_i64);
            let id = identifier.unwrap_or("None");
            let state = if worker_index.is_none() {
                self.background.snapshot_job_state(id)
            } else {
                None
            };
            let requested = if state.is_some_and(|s| s.visible) {
                Some(self.background.cancel_background(id))
            } else {
                self.subagents.request_cancel(id, worker_index)
            };
            let Some(requested) = requested else {
                let mut missing = error(format!("Task or subagent worker '{id}' was not found"));
                missing.model_output = Some("Task or subagent worker was not found".into());
                return Ok(missing);
            };
            cancellation =
                Some(json!({"id":identifier,"worker_index":worker_index,"requested":requested}));
        }
        let include_finished = call
            .args
            .get("include_finished")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let mut jobs = vec![];
        for snapshot in
            self.background
                .snapshots(identifier, true, include_finished || identifier.is_some())
        {
            let mut job = json!(snapshot);
            let end = if snapshot.status == "running" {
                monotonic()
            } else {
                snapshot.finished_at
            };
            job["elapsed_seconds"] = (end - snapshot.started_at).max(0.0).into();
            jobs.push(job);
        }
        let mut runs = vec![];
        for mut run in self.subagents.snapshots(identifier, include_finished)? {
            if identifier.is_some_and(|id| run.get("id").and_then(Value::as_str) != Some(id)) {
                continue;
            }
            if identifier.is_none()
                && !include_finished
                && run.get("status").and_then(Value::as_str) != Some("running")
            {
                continue;
            }
            let end = run
                .get("finished_at")
                .and_then(Value::as_f64)
                .unwrap_or_else(&clock);
            let start = run
                .get("started_at")
                .and_then(Value::as_f64)
                .ok_or("missing run start time")?;
            run.insert("elapsed_seconds".into(), (end - start).max(0.0).into());
            runs.push(run);
        }
        if let Some(id) = identifier.filter(|_| jobs.is_empty() && runs.is_empty()) {
            let mut missing = error(format!("Task or subagent run '{id}' was not found"));
            missing.model_output = Some("Task or subagent run was not found".into());
            return Ok(missing);
        }
        let mut data = json!({"shell_jobs":jobs,"subagent_runs":runs});
        if let Some(value) = cancellation {
            data["cancellation"] = value;
        }
        let output = serde_json::to_string_pretty(&data).map_err(|e| e.to_string())?;
        let snapshot = data.as_object().unwrap().clone();
        if identifier.is_some() {
            for key in ["shell_jobs", "subagent_runs"] {
                for item in data[key].as_array_mut().unwrap() {
                    item.as_object_mut().unwrap().remove("id");
                }
            }
            if let Some(cancel) = data.get_mut("cancellation") {
                *cancel = json!({"requested":cancel["requested"]});
            }
        }
        Ok(ToolResult {
            name: "tasks".into(),
            status: "ok".into(),
            output,
            model_output: Some(data.to_string()),
            data: snapshot,
            command: call.command.clone(),
            full_content: true,
            ..Default::default()
        })
    }
}
pub fn execute_unbound(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires injected task owners",
        call.tool_name
    ))
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let (level, fact) = if call.args.get("action").and_then(Value::as_str) == Some("cancel") {
        ("tool", "Cancels owned background work")
    } else {
        ("read_only", "Reads background task and subagent activity")
    };
    PermissionRequest {
        risk: RiskAssessment {
            level: level.into(),
            facts: vec![fact.into()],
        },
        operation: "tasks".into(),
        parameters: call.args.clone(),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"tasks".into(),
description:"Inspect or cancel background shell jobs and session-owned subagent runs or individual workers. Inspection includes phases, prompts, dependencies, models, timing, cancellation, usage, tool calls, output and results without waiting or consuming notifications".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "action": {
      "type": "string",
      "enum": [
        "inspect",
        "cancel"
      ],
      "description": "Defaults to inspect"
    },
    "worker_index": {
      "type": "integer",
      "minimum": 1,
      "description": "1-based worker index for cancel only. Omit to cancel the entire run"
    },
    "id": {
      "type": "string",
      "minLength": 1,
      "description": "Shell job or subagent run ID. Required for cancel"
    },
    "include_finished": {
      "type": "boolean",
      "description": "Include retained completed jobs and runs"
    }
  },
  "additionalProperties": false,
  "allOf": [
    {
      "if": {
        "properties": {
          "action": {
            "const": "cancel"
          }
        },
        "required": [
          "action"
        ]
      },
      "then": {
        "required": [
          "id"
        ]
      }
    },
    {
      "if": {
        "required": [
          "worker_index"
        ]
      },
      "then": {
        "properties": {
          "action": {
            "const": "cancel"
          }
        },
        "required": [
          "action",
          "id"
        ]
      }
    }
  ]
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "swarm",
    "planning"
  ],
  "scheduling": "parallel_safe",
  "stream_phase": "after_stream",
  "background_inspection": true
}"###).expect("Invalid built-in policy"),
category:"context".into(),..Default::default()};
    RegisteredTool::new(
        descriptor,
        ToolHandler::sync(execute_unbound),
        assess_permission,
    )
});
