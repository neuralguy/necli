use crate::{
    core::{
        models::{
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            primitives::JsonMap,
            tools::{ToolCall, ToolResult},
        },
        ports::session::SessionRepository,
    },
    infrastructure::persistence::sessions::format_local,
};
use chrono::NaiveDate;
use serde_json::{json, Value};
use std::sync::Arc;
pub fn _date_range_error(args: &JsonMap) -> Option<String> {
    let start = args.get("date_from")?.as_str()?;
    let end = args.get("date_to")?.as_str()?;
    (start > end).then(|| "date_from must not be later than date_to".into())
}
pub struct SearchSessionsTool {
    pub repository: Arc<dyn SessionRepository>,
}
impl SearchSessionsTool {
    pub fn new(repository: Arc<dyn SessionRepository>) -> Self {
        Self { repository }
    }
    pub fn execute(&self, call: &ToolCall, exclude_session_id: &str) -> Result<ToolResult, String> {
        let date = |field: &str| {
            call.args
                .get(field)
                .and_then(Value::as_str)
                .map(|s| NaiveDate::parse_from_str(s, "%Y-%m-%d"))
                .transpose()
                .map_err(|e| e.to_string())
        };
        let query = call
            .args
            .get("query")
            .and_then(Value::as_str)
            .ok_or("missing query")?;
        let limit = call
            .args
            .get("limit")
            .and_then(Value::as_i64)
            .ok_or("missing limit")?;
        let offset = call
            .args
            .get("offset")
            .and_then(Value::as_i64)
            .ok_or("missing offset")?;
        let mut result = ToolResult {
            name: call.tool_name.clone(),
            command: call.command.clone(),
            ..Default::default()
        };
        let found = match self.repository.search(
            query,
            exclude_session_id,
            date("date_from")?,
            date("date_to")?,
            limit,
            offset,
        ) {
            Ok(m) => m,
            Err(e) => {
                result.status = "error".into();
                result.exit_code = 1;
                let reason = if e
                    .split_once(": ")
                    .is_some_and(|(kind, _)| kind.ends_with("Error"))
                {
                    e
                } else if e.to_lowercase().contains("permission denied")
                    || e.to_lowercase().contains("access is denied")
                {
                    format!("PermissionError: {e}")
                } else {
                    format!("OSError: {e}")
                };
                result.output = format!("Session search failed: {reason}");
                return Ok(result);
            }
        };
        let mut lines = vec![format!("Found {} matching messages", found.matches.len())];
        for m in &found.matches {
            lines.extend([
                format!("\nSession: {} | {}", m.session_id, m.title),
                format!("Directory: {}", m.working_dir),
                format!(
                    "Message: {} | {} | {}",
                    m.message_id,
                    m.role,
                    format_local(m.timestamp, false)
                ),
                format!("Archive: {}", m.history_path),
                m.snippet.clone(),
            ]);
        }
        if found.has_more {
            lines.push(format!(
                "\nMore results available with offset={}",
                offset + found.matches.len() as i64
            ))
        }
        for warning in &found.warnings {
            lines.push(format!("\nWarning: {warning}"));
        }
        result.status = "ok".into();
        result.output = lines.join("\n");
        result.result_kind = "search_results".into();
        result.data =
            json!({"results":found.matches,"has_more":found.has_more,"warnings":found.warnings})
                .as_object()
                .unwrap()
                .clone();
        result.effects.push(ResourceEffect {
            kind: "read".into(),
            resource: "session archives".into(),
            ..Default::default()
        });
        Ok(result)
    }
}
pub fn execute_unbound(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires an injected session repository",
        call.tool_name
    ))
}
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
    let descriptor=ToolDescriptor{name:"search_sessions".into(),
description:"Search past saved sessions across all projects for literal text without case sensitivity. query must contain non-whitespace search text, never use a space to browse a date range. Searches user and assistant messages, including archived messages after compression, but excludes the current session. Optional date_from and date_to are inclusive local calendar dates of messages, formatted YYYY-MM-DD. Results are newest first and include excerpts and virtual history.json paths for the read tool. Maintains a local search index. Does not modify conversations".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "query": {
      "type": "string"
    },
    "date_from": {
      "type": "string",
      "format": "date"
    },
    "date_to": {
      "type": "string",
      "format": "date"
    },
    "limit": {
      "type": "integer",
      "minimum": 1,
      "maximum": 100,
      "default": 20
    },
    "offset": {
      "type": "integer",
      "minimum": 0,
      "maximum": 100000,
      "default": 0
    }
  },
  "required": [
    "query"
  ],
  "additionalProperties": false
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "parallel_safe",
  "stream_phase": "inline",
  "read_only": true
}"###).expect("Invalid built-in policy"),
category:"search".into(),
nonblank_arguments:vec!["query".into()],
argument_error:Some(std::sync::Arc::new(_date_range_error)),..Default::default()};
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::sync(execute_unbound),
        assess_permission,
    );
    tool.permission_required = false;
    tool.requires_unrestricted_filesystem = true;
    tool
});
