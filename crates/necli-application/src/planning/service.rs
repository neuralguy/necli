use crate::core::models::planning::{Plan, PlanError, StepStatus};
use crate::core::ports::plans::PlanRepository;
use regex::Regex;
use serde_json::{Map, Value};
use std::path::Path;
use std::sync::{Arc, LazyLock};
use unicode_casefold::UnicodeCaseFold;

#[derive(Debug, Clone)]
pub struct PlanCommand {
    pub action: String,
    pub data: Map<String, Value>,
}
#[derive(Debug, Clone)]
pub struct PlanCommandResult {
    pub plan: Option<Plan>,
    pub action: String,
    pub focus_index: Option<usize>,
    pub message: String,
    pub changed: bool,
}

pub fn plan_command_from_args(args: Map<String, Value>) -> Result<PlanCommand, String> {
    let action = args.get("action").ok_or("action")?;
    let action = action
        .as_str()
        .map(str::to_owned)
        .unwrap_or_else(|| action.to_string());
    Ok(PlanCommand { action, data: args })
}

pub fn strip_plan_progress(text: &str) -> String {
    static PROGRESS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^Plan \[\d+/\d+\]$").unwrap());
    let lines: Vec<_> = crate::application::splitlines(text)
        .into_iter()
        .filter(|line| {
            let candidate = line.trim();
            let candidate = candidate.strip_suffix(" — complete").unwrap_or(candidate);
            let candidate = candidate.strip_suffix(" — complete.").unwrap_or(candidate);
            !PROGRESS.is_match(candidate)
        })
        .collect();
    let mut result = lines.join("\n");
    while result.contains("\n\n\n") {
        result = result.replace("\n\n\n", "\n\n");
    }
    result.trim().to_owned()
}

fn get_str<'a>(data: &'a Map<String, Value>, key: &str) -> Result<&'a str, String> {
    data.get(key)
        .and_then(Value::as_str)
        .ok_or_else(|| format!("{key} must be a string"))
}

fn get_index(value: &Value) -> Result<i64, String> {
    value
        .as_i64()
        .map(|n| n.saturating_sub(1))
        .ok_or_else(|| "index must be an integer".into())
}

pub fn apply_plan_command(
    mut plan: Option<Plan>,
    command: PlanCommand,
) -> Result<PlanCommandResult, String> {
    let PlanCommand { action, data } = command;
    let reject = |plan, message: &str| {
        Ok(PlanCommandResult {
            plan,
            action: action.clone(),
            focus_index: None,
            message: message.to_owned(),
            changed: false,
        })
    };
    if action == "create" {
        let goal = get_str(&data, "goal")?.trim();
        if goal.is_empty() {
            return reject(plan, "Plan goal must contain text");
        }
        let mut created = Plan::new(goal);
        let steps = data
            .get("steps")
            .and_then(Value::as_array)
            .ok_or("steps must be a list")?;
        match created.set_steps(steps) {
            Ok(()) => (),
            Err(PlanError::ValueError(msg)) => return reject(plan, msg),
            Err(error) => return Err(error.to_string()),
        }
        created.ensure_progress(0);
        return Ok(PlanCommandResult {
            focus_index: created.current_step_index(),
            plan: Some(created),
            action,
            message: format!("Plan created: {goal}"),
            changed: true,
        });
    }
    let Some(active) = plan.as_mut() else {
        return reject(None, "No active plan exists");
    };
    let mut focus = None;
    let message = match action.as_str() {
        "update" => {
            let updates: Vec<_> = if let Some(items) = data.get("updates").and_then(Value::as_array)
            {
                items
                    .iter()
                    .map(|v| v.as_object().cloned().ok_or("updates must be objects"))
                    .collect::<Result<_, _>>()?
            } else if let Some(indices) = data.get("index").and_then(Value::as_array) {
                indices
                    .iter()
                    .map(|n| {
                        let mut item = data.clone();
                        item.insert("index".into(), n.clone());
                        item
                    })
                    .collect()
            } else {
                vec![data]
            };
            let mut resolved = vec![];
            for item in &updates {
                let mut index = active.current_step_index();
                if let Some(value) = item.get("index") {
                    index = usize::try_from(get_index(value)?).ok();
                } else if item.contains_key("title") {
                    let title = get_str(item, "title")?
                        .trim()
                        .case_fold()
                        .collect::<String>();
                    if !title.is_empty() {
                        index = active.steps.iter().position(|step| {
                            step.title
                                .as_str()
                                .case_fold()
                                .collect::<String>()
                                .contains(&title)
                        });
                    }
                }
                let Some(i) = index.filter(|&i| i < active.total()) else {
                    return reject(plan, "Plan update did not resolve a step");
                };
                resolved.push((i, get_str(item, "status")?.parse::<StepStatus>()?));
            }
            if resolved.is_empty() {
                return reject(plan, "Plan update did not resolve a step");
            }
            // First resolve every target against the same snapshot. Invalid batches are atomic.
            for &(i, status) in &resolved {
                active.update_step(i as i64, status)?;
                focus = Some(i);
            }
            let descriptions: Vec<_> = resolved
                .iter()
                .map(|(i, s)| format!("step {} is {}", i + 1, s.value()))
                .collect();
            format!("Plan updated: {}", descriptions.join(", "))
        }
        "add_step" => {
            let i = data
                .get("index")
                .map(get_index)
                .transpose()?
                .unwrap_or(active.total() as i64);
            if !(0..=active.total() as i64).contains(&i) {
                return reject(plan, "Plan insertion index is out of range");
            }
            let title = get_str(&data, "title")?.trim();
            if title.is_empty() {
                return reject(plan, "Plan step title must contain text");
            }
            let status = if data.contains_key("status") {
                get_str(&data, "status")?.parse()?
            } else {
                StepStatus::PENDING
            };
            active.add_step(title, Some(i), status)?;
            active.ensure_progress(i);
            focus = Some(i as usize);
            format!("Plan updated: step {} added", i + 1)
        }
        "remove_step" => {
            let i = get_index(data.get("index").ok_or("index")?)?;
            if !(0..active.total() as i64).contains(&i) {
                return reject(plan, "Plan removal index is out of range");
            }
            active.remove_step(i)?;
            focus = Some(i as usize);
            format!("Plan updated: step {} removed", i + 1)
        }
        _ => return reject(plan, "Plan action is invalid"),
    };
    Ok(PlanCommandResult {
        plan,
        action,
        focus_index: focus,
        message,
        changed: true,
    })
}

pub struct PlanService {
    pub repository: Arc<dyn PlanRepository>,
    pub plan: Option<Plan>,
}

impl PlanService {
    pub fn new(repository: Arc<dyn PlanRepository>) -> Self {
        Self {
            repository,
            plan: None,
        }
    }
    pub fn load(&mut self) -> Result<Option<Plan>, String> {
        self.plan = self.repository.load()?;
        Ok(self.plan.clone())
    }
    pub fn relocate(&mut self, directory: &Path) {
        self.repository = self.repository.for_location(directory);
        self.plan = None;
    }
    pub fn apply(&mut self, command: PlanCommand) -> Result<PlanCommandResult, String> {
        let result = apply_plan_command(self.plan.clone(), command)?;
        if result.changed {
            self.plan = result.plan.clone();
            let plan = self
                .plan
                .as_ref()
                .expect("changed commands always return a plan");
            if plan.is_complete() {
                self.repository.delete()?;
            } else {
                self.repository.save(plan)?;
            }
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    fn command(data: Value) -> PlanCommand {
        plan_command_from_args(data.as_object().unwrap().clone()).unwrap()
    }
    #[test]
    fn updating_one_bad_step_cancels_the_batch() {
        let plan = apply_plan_command(
            None,
            command(json!({"action":"create","goal":" g ","steps":[{"title":"a"},{"title":"b"}]})),
        )
        .unwrap()
        .plan;
        let result = apply_plan_command(
            plan.clone(),
            command(json!({"action":"update","index":[1,3],"status":"done"})),
        )
        .unwrap();
        assert!(!result.changed);
        assert_eq!(result.plan, plan);
        let result = apply_plan_command(plan, command(json!({"action":"update","updates":[{"title":"A","status":"done"},{"index":2,"status":"skipped"}]}))).unwrap();
        assert!(result.plan.unwrap().is_complete());
        assert_eq!(
            result.message,
            "Plan updated: step 1 is done, step 2 is skipped"
        );
        assert_eq!(result.focus_index, Some(1));
    }
    #[test]
    fn strips_progress_only_on_separate_lines() {
        assert_eq!(
            strip_plan_progress("ok\r\nPlan [1/2]\rPlan [3/3] — complete.\n\n\ninline Plan [1/1]"),
            "ok\n\ninline Plan [1/1]"
        );
    }
}
