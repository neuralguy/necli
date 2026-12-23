use crate::{
    application::planning::service::{plan_command_from_args, PlanService},
    core::{
        models::{
            agent_events::PlanUpdated,
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolResult},
        },
        ports::events::EventSink,
    },
};
use parking_lot::Mutex;
use serde_json::json;
use std::sync::Arc;
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "tool".into(),
            facts: vec![format!(
                "Plan action: {}",
                call.args["action"].as_str().unwrap_or_default()
            )],
        },
        operation: "plan".into(),
        parameters: json!({"action":call.args["action"]})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    }
}
pub struct PlanTool {
    pub service: Arc<Mutex<PlanService>>,
    pub event_sink: Arc<dyn EventSink>,
}
impl PlanTool {
    pub fn new(service: Arc<Mutex<PlanService>>, event_sink: Arc<dyn EventSink>) -> Self {
        Self {
            service,
            event_sink,
        }
    }
    pub fn execute(&self, call: &ToolCall) -> Result<ToolResult, String> {
        let outcome = self
            .service
            .lock()
            .apply(plan_command_from_args(call.args.clone())?)?;
        let mut result = ToolResult {
            name: call.tool_name.clone(),
            output: outcome.message,
            command: call.command.clone(),
            ..Default::default()
        };
        if !outcome.changed {
            result.exit_code = 1;
            result.status = "error".into();
            return Ok(result);
        }
        let plan = outcome.plan.ok_or("Updated plan missing")?;
        self.event_sink.emit(
            &PlanUpdated {
                plan: plan.clone(),
                action: outcome.action,
                focus_index: outcome.focus_index.map(|i| i as i64),
            }
            .into(),
        );
        result.model_output = Some(match plan.current_step_index() {
            Some(index) => format!(
                "{} complete, current step {}",
                plan.progress_str(),
                index + 1
            ),
            None if plan.is_complete() => "Plan complete".into(),
            None => "OK".into(),
        });
        let rendered = plan.render_for_context();
        if !rendered.is_empty() {
            result.output.push('\n');
            result.output.push_str(&rendered);
        }
        result.status = "ok".into();
        result.result_kind = "plan".into();
        result.effects.push(ResourceEffect {
            kind: "modify".into(),
            resource: "agent plan".into(),
            metadata: json!({"resource_type":"plan"}).as_object().unwrap().clone(),
            ..Default::default()
        });
        Ok(result)
    }
}
pub fn execute_unbound_plan(call: &ToolCall) -> ToolResult {
    ToolResult {
        name: call.tool_name.clone(),
        status: "error".into(),
        output: "Plan commands require a run-owned plan service".into(),
        exit_code: 1,
        command: call.command.clone(),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor=ToolDescriptor{name:"plan".into(),
description:"Create or update a task plan and track progress".into(),
input_schema:serde_json::from_str(r###"{
  "type": "object",
  "properties": {
    "action": {
      "type": "string",
      "enum": [
        "create",
        "update",
        "add_step",
        "remove_step"
      ]
    },
    "goal": {
      "type": "string",
      "minLength": 1,
      "description": "Required for create. State the goal on one line"
    },
    "steps": {
      "type": "array",
      "minItems": 3,
      "items": {
        "type": "object",
        "properties": {
          "title": {
            "type": "string",
            "description": "Concrete step"
          },
          "status": {
            "type": "string",
            "enum": [
              "pending",
              "in_progress",
              "done",
              "skipped"
            ]
          }
        },
        "required": [
          "title"
        ],
        "additionalProperties": false
      },
      "description": "Required for create, with at least three concrete steps"
    },
    "index": {
      "oneOf": [
        {
          "type": "integer",
          "minimum": 1
        },
        {
          "type": "array",
          "items": {
            "type": "integer",
            "minimum": 1
          },
          "minItems": 1
        }
      ],
      "description": "1-based index. Required for remove_step, optional for add_step, and may be a list only for update"
    },
    "title": {
      "type": "string",
      "minLength": 1,
      "description": "Required for add_step. In update, selects a step by title"
    },
    "status": {
      "type": "string",
      "enum": [
        "pending",
        "in_progress",
        "done",
        "skipped"
      ],
      "description": "New step status. Update requires status or updates"
    },
    "updates": {
      "type": "array",
      "items": {
        "type": "object",
        "properties": {
          "index": {
            "type": "integer",
            "minimum": 1,
            "description": "1-based step index"
          },
          "title": {
            "type": "string",
            "minLength": 1,
            "description": "Step title"
          },
          "status": {
            "type": "string",
            "enum": [
              "pending",
              "in_progress",
              "done",
              "skipped"
            ],
            "description": "New status"
          }
        },
        "required": [
          "status"
        ],
        "anyOf": [
          {
            "required": [
              "index"
            ]
          },
          {
            "required": [
              "title"
            ]
          }
        ],
        "additionalProperties": false
      },
      "description": "Batch update. Each change needs an index or a title"
    }
  },
  "required": [
    "action"
  ],
  "additionalProperties": false,
  "allOf": [
    {
      "if": {
        "properties": {
          "action": {
            "const": "create"
          }
        }
      },
      "then": {
        "required": [
          "goal",
          "steps"
        ]
      }
    },
    {
      "if": {
        "properties": {
          "action": {
            "const": "update"
          }
        }
      },
      "then": {
        "anyOf": [
          {
            "required": [
              "status"
            ]
          },
          {
            "required": [
              "updates"
            ]
          }
        ]
      }
    },
    {
      "if": {
        "properties": {
          "action": {
            "const": "add_step"
          }
        }
      },
      "then": {
        "required": [
          "title"
        ],
        "properties": {
          "index": {
            "type": "integer",
            "minimum": 1
          }
        }
      }
    },
    {
      "if": {
        "properties": {
          "action": {
            "const": "remove_step"
          }
        }
      },
      "then": {
        "required": [
          "index"
        ],
        "properties": {
          "index": {
            "type": "integer",
            "minimum": 1
          }
        }
      }
    }
  ]
}"###).expect("Invalid built-in input_schema"),
policy:serde_json::from_str(r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream",
  "always_enabled": true
}"###).expect("Invalid built-in policy"),
category:"planning".into(),
result_kind:"plan".into(),..Default::default()};
    RegisteredTool::new(
        descriptor,
        ToolHandler::plain(execute_unbound_plan),
        assess_permission,
    )
});
