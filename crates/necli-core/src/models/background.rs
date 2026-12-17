use serde::{Deserialize, Serialize};

/// Carry immutable managed job metadata without retained output
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BackgroundJobState {
    pub id: String,
    pub command: String,
    pub cwd: String,
    pub source_tool_call_id: String,
    pub status: String,
    pub exit_code: i64,
    pub started_at: f64,
    pub finished_at: f64,
    pub delivered: bool,
    pub revision: i64,
    pub cancel_requested: bool,
    pub deliver_result: bool,
    pub visible: bool,
    pub timeout: f64,
}

/// Carry managed job metadata and the complete retained output
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BackgroundJobSnapshot {
    pub id: String,
    pub command: String,
    pub cwd: String,
    pub source_tool_call_id: String,
    pub status: String,
    pub exit_code: i64,
    pub started_at: f64,
    pub finished_at: f64,
    pub delivered: bool,
    pub revision: i64,
    pub cancel_requested: bool,
    pub deliver_result: bool,
    pub visible: bool,
    pub timeout: f64,
    pub output: String,
}

/// Carry a completed background shell event until provider serialization
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BackgroundTaskNotification {
    pub task_id: String,
    pub source_tool_call_id: String,
    pub status: String,
    pub exit_code: i64,
    pub elapsed_seconds: f64,
    pub command: String,
    pub cwd: String,
    pub output: String,
}

impl BackgroundJobSnapshot {
    pub fn state(&self) -> BackgroundJobState {
        BackgroundJobState {
            id: self.id.clone(),
            command: self.command.clone(),
            cwd: self.cwd.clone(),
            source_tool_call_id: self.source_tool_call_id.clone(),
            status: self.status.clone(),
            exit_code: self.exit_code,
            started_at: self.started_at,
            finished_at: self.finished_at,
            delivered: self.delivered,
            revision: self.revision,
            cancel_requested: self.cancel_requested,
            deliver_result: self.deliver_result,
            visible: self.visible,
            timeout: self.timeout,
        }
    }
}
