use crate::core::{
    models::{
        interaction::PollRequest,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolResult},
    },
    ports::interaction::UserInteractionPort,
};
use std::sync::Arc;
pub struct PollTool {
    pub interaction_port: Arc<dyn UserInteractionPort>,
}
impl PollTool {
    pub fn new(interaction_port: Arc<dyn UserInteractionPort>) -> Self {
        Self { interaction_port }
    }
    pub async fn execute(&self, call: &ToolCall) -> Result<ToolResult, String> {
        let request = PollRequest {
            steps: serde_json::from_value(call.args.get("steps").cloned().ok_or("missing steps")?)
                .map_err(|e| e.to_string())?,
        };
        let answers = self.interaction_port.poll(request).await?;
        let model_output = answers
            .iter()
            .enumerate()
            .map(|(index, answer)| {
                let options = call.args["steps"][index]["options"].as_array();
                let selections = answer
                    .selections
                    .iter()
                    .map(|selection| {
                        match options
                            .and_then(|items| items.iter().position(|item| item == selection))
                        {
                            Some(i) => format!("option {}", i + 1),
                            None => serde_json::json!(selection).to_string(),
                        }
                    })
                    .collect::<Vec<_>>();
                format!("Q{}: {}", index + 1, selections.join(", "))
            })
            .collect::<Vec<_>>()
            .join("\n");
        let output = answers
            .iter()
            .map(|a| format!("Q: {}\nA: {}", a.question, a.selections.join(", ")))
            .collect::<Vec<_>>()
            .join("\n\n");
        Ok(ToolResult {
            name: "poll".into(),
            status: "ok".into(),
            command: call.command.clone(),
            output,
            model_output: Some(model_output),
            result_kind: "interaction".into(),
            ..Default::default()
        })
    }
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "tool".into(),
            facts: vec!["Requests user input".into()],
        },
        operation: "poll".into(),
        parameters: call.args.clone(),
        ..Default::default()
    }
}
pub async fn execute_unbound_poll(call: &ToolCall) -> ToolResult {
    ToolResult {
        name: call.tool_name.clone(),
        status: "error".into(),
        exit_code: 1,
        command: call.command.clone(),
        output: "Poll interaction is unsupported in this interface".into(),
        result_kind: "interaction".into(),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"poll".into(),
description:"Ask the user one or more questions with options. Set multiple=true on a step to allow multiple selections. A step without user activity for 30 seconds is skipped with a live countdown, any user input dismisses the countdown".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "steps": {
      "type": "array",
      "minItems": 1,
      "maxItems": 10,
      "description": "Up to ten questions, with up to four options each",
      "items": {
        "type": "object",
        "properties": {
          "question": {
            "type": "string",
            "minLength": 1
          },
          "options": {
            "type": "array",
            "items": {
              "type": "string"
            },
            "maxItems": 4
          },
          "multiple": {
            "type": "boolean",
            "default": false
          }
        },
        "required": [
          "question",
          "options"
        ],
        "additionalProperties": false
      }
    }
  },
  "required": [
    "steps"
  ],
  "additionalProperties": false
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream"
}"###).expect("Invalid built-in policy"),
category:"interaction".into(),
result_kind:"interaction".into(),..Default::default()};
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::Async(std::sync::Arc::new(|call, _| {
            Box::pin(async move { Ok(execute_unbound_poll(&call).await) })
        })),
        assess_permission,
    );
    tool.permission_required = false;
    tool
});
