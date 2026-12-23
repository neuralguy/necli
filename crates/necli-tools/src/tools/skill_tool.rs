use crate::{
    application::skills::service::{format_skill_instructions, SkillService},
    core::models::{
        effects::ResourceEffect,
        permission::{PermissionRequest, RiskAssessment},
        tools::{ToolCall, ToolResult},
    },
};
use serde_json::json;
use std::sync::Arc;
pub struct SkillTool {
    pub skill_service: Arc<SkillService>,
}
impl SkillTool {
    pub fn new(skill_service: Arc<SkillService>) -> Self {
        Self { skill_service }
    }
    pub fn execute(&self, call: &ToolCall) -> Result<ToolResult, String> {
        let name = call
            .args
            .get("name")
            .and_then(|v| v.as_str())
            .ok_or("missing name")?;
        let mut result = ToolResult {
            name: call.tool_name.clone(),
            command: call.command.clone(),
            ..Default::default()
        };
        if let Some(skill) = self.skill_service.load(name)? {
            result.status = "ok".into();
            result.output = format_skill_instructions(&skill, None)?;
            result.model_output = result
                .output
                .strip_prefix(&format!("Skill: {}\n", skill.name))
                .map(str::to_owned);
            result.result_kind = "instructions".into();
            result.full_content = true;
            result.data = json!({"code":"skill.loaded","name":skill.name})
                .as_object()
                .unwrap()
                .clone();
            result.effects.push(ResourceEffect {
                kind: "read".into(),
                resource: name.into(),
                metadata: json!({"resource_type":"skill"})
                    .as_object()
                    .unwrap()
                    .clone(),
                ..Default::default()
            });
        } else {
            let available = self
                .skill_service
                .list()?
                .into_iter()
                .map(|s| s.name)
                .collect::<Vec<_>>();
            result.status = "error".into();
            result.exit_code = 1;
            result.output = format!("Skill '{name}' not found");
            result.model_output = Some("Skill not found".into());
            result.data = json!({"code":"skill.not_found","name":name,"available":available})
                .as_object()
                .unwrap()
                .clone();
        }
        Ok(result)
    }
}
pub fn execute_unbound_skill(call: &ToolCall) -> Result<ToolResult, String> {
    Err(format!(
        "Tool '{}' requires an injected skill service",
        call.tool_name
    ))
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Loads instructions from the skill catalog".into()],
        },
        operation: "skill".into(),
        resources: vec![call.args["name"].as_str().unwrap_or_default().into()],
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor = ToolDescriptor {
        name: "skill".into(),
        description: "Load a skill".into(),
        input_schema: serde_json::from_str(
            r###"{
  "type": "object",
  "properties": {
    "name": {
      "type": "string",
      "minLength": 1,
      "pattern": "^\\S(?:.*\\S)?$"
    }
  },
  "required": [
    "name"
  ]
}"###,
        )
        .expect("Invalid built-in input_schema"),
        policy: serde_json::from_str(
            r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "serial",
  "stream_phase": "after_stream",
  "context_retention": "persistent"
}"###,
        )
        .expect("Invalid built-in policy"),
        category: "context".into(),
        result_kind: "instructions".into(),
        ..Default::default()
    };
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::sync(execute_unbound_skill),
        assess_permission,
    );
    tool.requires_unrestricted_filesystem = true;
    tool
});
