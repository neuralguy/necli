use crate::core::models::{subagents::SubagentTask, workspace::AgentPreset};
use indexmap::IndexMap;
use serde_json::{Map, Value};

pub type Presets = IndexMap<String, AgentPreset>;

pub fn build_subagent_task(
    raw: &Map<String, Value>,
    location: &str,
    phase: &str,
    phase_index: i64,
    brief: &str,
    presets: Option<&Presets>,
) -> Result<SubagentTask, String> {
    let string = |key: &str| {
        raw.get(key)
            .and_then(Value::as_str)
            .ok_or_else(|| format!("{location}: missing {key}"))
    };
    let requested = raw
        .get("role")
        .and_then(Value::as_str)
        .unwrap_or("implement")
        .trim();
    let preset = presets.and_then(|p| p.get(requested));
    let role = preset.map(|p| p.base.as_str()).unwrap_or(requested);
    if role == "merge" {
        return Err(format!(
            "{location}: {role} is reserved for automatic orchestration"
        ));
    }
    if !matches!(role, "scout" | "implement" | "verify") {
        return Err(format!("{location}: unknown role '{role}'"));
    }
    let acceptance: Vec<_> = raw
        .get("acceptance")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .map(|s| {
            s.as_str()
                .map(|s| s.trim().to_owned())
                .ok_or("acceptance criteria must be strings")
        })
        .collect::<Result<_, _>>()?;
    if role == "implement" && acceptance.is_empty() {
        return Err(format!(
            "{location}: implement requires acceptance criteria"
        ));
    }
    let code = raw.get("code").and_then(Value::as_bool).unwrap_or(false);
    if code && role != "scout" {
        return Err(format!("{location}: code is only available for scout"));
    }
    let routed = |name| match raw.get(name) {
        None => Some("default"),
        Some(v) => v.as_str(),
    };
    let model = routed("model").map(str::trim);
    if let Some(m @ ("main" | "help")) = model {
        return Err(format!(
            "{location}: model '{m}' is reserved for internal routing"
        ));
    }
    let depends_on: Vec<_> = raw
        .get("depends_on")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .map(|v| {
            v.as_i64()
                .or_else(|| v.as_str()?.trim().parse().ok())
                .ok_or_else(|| format!("{location}: depends_on contains non-integer {v}"))
        })
        .collect::<Result<_, _>>()?;
    Ok(SubagentTask {
        prompt: string("prompt")?.trim().to_owned(),
        label: Some(string("label")?.trim().to_owned()),
        role: role.to_owned(),
        model: model.map(str::to_owned),
        provider: routed("provider").map(str::to_owned),
        preset: preset.map(|_| requested.to_owned()),
        preset_snapshot: preset.cloned(),
        depends_on,
        acceptance,
        phase: Some(phase.into()),
        phase_index,
        brief: brief.into(),
        effort: raw
            .get("effort")
            .and_then(Value::as_str)
            .unwrap_or("default")
            .to_owned(),
        code,
        ..Default::default()
    })
}

pub fn build_subagent_task_specs(
    args: &Map<String, Value>,
    mode: &str,
    presets: Option<&Presets>,
) -> Result<(Vec<SubagentTask>, String), String> {
    if mode != "agent" {
        return Err(format!("subagent is unavailable in mode '{mode}'"));
    }
    let task = build_subagent_task(args, "task 1", "", 0, "", presets)?;
    let label = format!("1 task: {}", task.label.as_deref().unwrap_or_default());
    Ok((vec![task], label))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn role_and_model_validation_reuse_preset() {
        let raw =
            json!({"prompt":" inspect ","role":"look","label":" code ","code":true,"model":null});
        let presets = Presets::from([(
            "look".into(),
            AgentPreset {
                base: "scout".into(),
                ..Default::default()
            },
        )]);
        let (tasks, label) =
            build_subagent_task_specs(raw.as_object().unwrap(), "agent", Some(&presets)).unwrap();
        assert_eq!(label, "1 task: code");
        assert_eq!(tasks[0].role, "scout");
        assert_eq!(tasks[0].model, None);
        let bad = json!({"role":"implement","acceptance":[]});
        assert_eq!(
            build_subagent_task_specs(bad.as_object().unwrap(), "agent", None).unwrap_err(),
            "task 1: implement requires acceptance criteria"
        );
    }
}
