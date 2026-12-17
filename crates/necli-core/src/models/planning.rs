use serde::{Deserialize, Serialize};

/// Define step lifecycle states
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default, Serialize, Deserialize)]
pub enum StepStatus {
    #[default]
    #[serde(rename = "pending")]
    Pending,
    #[serde(rename = "in_progress")]
    InProgress,
    #[serde(rename = "done")]
    Done,
    #[serde(rename = "skipped")]
    Skipped,
}

impl StepStatus {
    pub const PENDING: Self = Self::Pending;
    pub const IN_PROGRESS: Self = Self::InProgress;
    pub const DONE: Self = Self::Done;
    pub const SKIPPED: Self = Self::Skipped;
    pub const fn as_str(self) -> &'static str {
        self.value()
    }
    pub const fn value(self) -> &'static str {
        match self {
            Self::Pending => "pending",
            Self::InProgress => "in_progress",
            Self::Done => "done",
            Self::Skipped => "skipped",
        }
    }
}

impl std::str::FromStr for StepStatus {
    type Err = String;
    fn from_str(value: &str) -> Result<Self, String> {
        match value {
            "pending" => Ok(Self::Pending),
            "in_progress" => Ok(Self::InProgress),
            "done" => Ok(Self::Done),
            "skipped" => Ok(Self::Skipped),
            _ => Err(format!("{value:?} is not a valid StepStatus")),
        }
    }
}
impl std::fmt::Display for StepStatus {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.value())
    }
}

/// Store a step title and status
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct PlanStep {
    pub title: String,
    pub status: StepStatus,
}

impl Default for PlanStep {
    fn default() -> Self {
        Self {
            title: Default::default(),
            status: StepStatus::PENDING,
        }
    }
}

/// Own ordered execution steps
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Plan {
    pub goal: String,
    pub steps: Vec<PlanStep>,
}

use super::primitives::{JsonMap, JsonValue};

pub type PlanStepSnapshot = JsonMap;
pub type PlanSnapshot = JsonMap;

pub fn parse_status(value: &JsonValue) -> Option<StepStatus> {
    value.as_str()?.parse().ok()
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PlanError {
    ValueError(&'static str),
    TypeError(&'static str),
    IndexError(String),
}

impl std::fmt::Display for PlanError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::ValueError(msg) | Self::TypeError(msg) => msg,
            Self::IndexError(msg) => msg,
        })
    }
}
impl std::error::Error for PlanError {}
impl From<PlanError> for String {
    fn from(err: PlanError) -> Self {
        err.to_string()
    }
}

impl PlanStep {
    pub fn to_dict(&self) -> PlanStepSnapshot {
        JsonMap::from_iter([
            ("title".into(), self.title.clone().into()),
            ("status".into(), self.status.value().into()),
        ])
    }

    pub fn from_dict(data: &JsonMap) -> Result<Self, PlanError> {
        let title = data
            .get("title")
            .and_then(JsonValue::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or(PlanError::ValueError("Plan step title must contain text"))?;
        let status = match data.get("status") {
            None => StepStatus::Pending,
            Some(value) => {
                parse_status(value).ok_or(PlanError::ValueError("Plan step status is invalid"))?
            }
        };
        Ok(Self {
            title: title.to_owned(),
            status,
        })
    }
}

impl Plan {
    pub fn new(goal: impl Into<String>) -> Self {
        Self {
            goal: goal.into(),
            steps: vec![],
        }
    }

    /// Replace the steps only if all inputs validate.
    pub fn set_steps(&mut self, steps: &[JsonValue]) -> Result<(), PlanError> {
        let mut parsed_steps = Vec::with_capacity(steps.len());
        for step in steps {
            let item = step
                .as_object()
                .ok_or(PlanError::TypeError("Plan steps must be objects"))?;
            parsed_steps.push(PlanStep::from_dict(item)?);
        }
        self.steps = parsed_steps;
        Ok(())
    }

    /// Keep the first active step, or find the next pending step with wraparound.
    pub fn ensure_progress(&mut self, preferred_start: i64) -> Option<usize> {
        let mut active_index = None;
        for (index, step) in self.steps.iter_mut().enumerate() {
            if step.status == StepStatus::InProgress {
                if active_index.is_some() {
                    step.status = StepStatus::Pending;
                } else {
                    active_index = Some(index);
                }
            }
        }
        if active_index.is_some() || self.steps.is_empty() {
            return active_index;
        }
        let start_index = preferred_start.clamp(0, self.steps.len() as i64) as usize;
        for index in (start_index..self.steps.len()).chain(0..start_index) {
            if self.steps[index].status == StepStatus::Pending {
                self.steps[index].status = StepStatus::InProgress;
                return Some(index);
            }
        }
        None
    }

    fn checked_index(&self, index: i64) -> Result<usize, PlanError> {
        if !(0..self.steps.len() as i64).contains(&index) {
            return Err(PlanError::IndexError(format!(
                "Plan step index {index} is out of range"
            )));
        }
        Ok(index as usize)
    }

    fn clear_other_active(&mut self, index: usize) {
        for (other_index, step) in self.steps.iter_mut().enumerate() {
            if other_index != index && step.status == StepStatus::InProgress {
                step.status = StepStatus::Pending;
            }
        }
    }

    pub fn update_step(&mut self, index: i64, status: StepStatus) -> Result<(), PlanError> {
        let i = self.checked_index(index)?;
        if status == StepStatus::InProgress {
            self.clear_other_active(i);
        }
        self.steps[i].status = status;
        if matches!(status, StepStatus::Done | StepStatus::Skipped) {
            self.ensure_progress(index + 1);
        }
        Ok(())
    }

    pub fn add_step(
        &mut self,
        title: impl Into<String>,
        index: Option<i64>,
        status: StepStatus,
    ) -> Result<(), PlanError> {
        let index = index.unwrap_or(self.steps.len() as i64);
        if !(0..=self.steps.len() as i64).contains(&index) {
            return Err(PlanError::IndexError(format!(
                "Plan insertion index {index} is out of range"
            )));
        }
        self.steps.insert(
            index as usize,
            PlanStep {
                title: title.into(),
                status,
            },
        );
        if status == StepStatus::InProgress {
            self.clear_other_active(index as usize);
        }
        Ok(())
    }

    pub fn remove_step(&mut self, index: i64) -> Result<(), PlanError> {
        let i = self.checked_index(index)?;
        let current_index = self.current_step_index();
        self.steps.remove(i);
        if current_index == Some(i)
            || !self
                .steps
                .iter()
                .any(|s| s.status == StepStatus::InProgress)
        {
            self.ensure_progress(index.min(self.steps.len() as i64));
        }
        Ok(())
    }

    pub fn total(&self) -> usize {
        self.steps.len()
    }
    pub fn done_count(&self) -> usize {
        self.steps
            .iter()
            .filter(|s| matches!(s.status, StepStatus::Done | StepStatus::Skipped))
            .count()
    }
    pub fn current_step(&self) -> Option<&PlanStep> {
        self.steps.get(self.current_step_index()?)
    }
    pub fn current_step_index(&self) -> Option<usize> {
        self.steps
            .iter()
            .position(|s| s.status == StepStatus::InProgress)
            .or_else(|| {
                self.steps
                    .iter()
                    .position(|s| s.status == StepStatus::Pending)
            })
    }
    pub fn is_complete(&self) -> bool {
        self.total() > 0 && self.done_count() == self.total()
    }
    pub fn progress_str(&self) -> String {
        format!("{}/{}", self.done_count(), self.total())
    }
    pub fn render_for_context(&self) -> String {
        if self.steps.is_empty() {
            return String::new();
        }
        if self.current_step_index().is_none() {
            if self.is_complete() {
                return format!("Plan [{}] — complete", self.progress_str());
            }
            return String::new();
        }
        self.steps
            .iter()
            .enumerate()
            .map(|(index, step)| format!("{}. [{}] {}", index + 1, step.status.value(), step.title))
            .collect::<Vec<_>>()
            .join("\n")
    }
}

pub fn plan_to_snapshot(plan: &Plan) -> PlanSnapshot {
    JsonMap::from_iter([
        ("goal".into(), plan.goal.clone().into()),
        (
            "steps".into(),
            JsonValue::Array(
                plan.steps
                    .iter()
                    .map(|s| JsonValue::Object(s.to_dict()))
                    .collect(),
            ),
        ),
    ])
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn progression_preserves_original_policy() {
        let mut plan = Plan::new("one");
        assert!(!plan.is_complete());
        plan.set_steps(&[
            json!({"title":"  a  "}),
            json!({"title":"b","status":"in_progress"}),
            json!({"title":"c","status":"in_progress"}),
        ])
        .unwrap();
        assert_eq!(plan.ensure_progress(2), Some(1));
        assert_eq!(
            plan.render_for_context(),
            "1. [pending] a\n2. [in_progress] b\n3. [pending] c"
        );
        plan.update_step(1, StepStatus::Skipped).unwrap();
        assert_eq!(plan.current_step_index(), Some(2));
        plan.update_step(2, StepStatus::Done).unwrap();
        assert_eq!(plan.current_step_index(), Some(0));
        plan.remove_step(0).unwrap();
        assert_eq!(plan.render_for_context(), "Plan [2/2] — complete");
        plan.add_step("new", Some(0), StepStatus::InProgress)
            .unwrap();
        assert_eq!(plan.current_step().unwrap().title, "new");
        assert_eq!(
            plan_to_snapshot(&plan)["steps"][0],
            json!({"title":"new","status":"in_progress"})
        );
    }
    #[test]
    fn failed_replacement_is_atomic_and_indices_are_signed() {
        let mut plan = Plan::new("");
        plan.add_step("one", None, StepStatus::Pending).unwrap();
        assert_eq!(
            plan.set_steps(&[json!({"title":"other"}), json!({"title":" \n"})])
                .unwrap_err()
                .to_string(),
            "Plan step title must contain text"
        );
        assert_eq!(plan.current_step().unwrap().title, "one");
        assert!(plan
            .set_steps(&[json!({"title":"x","status":null})])
            .is_err());
        assert_eq!(
            plan.remove_step(-1).unwrap_err().to_string(),
            "Plan step index -1 is out of range"
        );
        assert_eq!(plan.ensure_progress(8), Some(0));
    }
}
