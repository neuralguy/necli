use super::archive::ArchiveReference;
use super::planning::Plan;
use super::primitives::JsonMap;
use super::subagents::SubagentResult;
use super::subagents::SubagentTask;
use super::tools::ToolCall;
use super::tools::ToolResult;
use crate::ports::cancellation::SubagentControlPort;
use serde::{Deserialize, Serialize};
use std::sync::Arc;

/// Describe the start of a tool call
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolStarted {
    pub call: ToolCall,
    pub subtitle: String,
    pub elapsed_seconds: f64,
}

/// Describe the completion of a tool call
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolFinished {
    pub call: ToolCall,
    pub result: ToolResult,
    pub subtitle: String,
    pub elapsed_seconds: f64,
}

/// Describe a durable boundary before dispatch or after an individual result
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolCheckpoint {
    pub call: ToolCall,
    pub result: Option<ToolResult>,
}

/// Describe a completed model response
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ModelResponseReceived {
    pub text: String,
    pub usage: Option<JsonMap>,
    pub reasoning: String,
    pub cancelled: bool,
    pub calls: Vec<JsonMap>,
    pub recorded: bool,
    pub incomplete: bool,
}

/// Report the final outcome rather than an individual model response
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct TurnCompleted {
    pub text: String,
    pub interrupted: bool,
}

/// Notify presentation owners after durable compression publication
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct HistoryArchived {}

/// Describe a change to the active plan
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct PlanUpdated {
    pub plan: Plan,
    pub action: String,
    pub focus_index: Option<i64>,
}

/// Describe a presentation status update
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StatusChanged {
    pub message: String,
    pub level: String,
    pub indent: i64,
}

impl Default for StatusChanged {
    fn default() -> Self {
        Self {
            message: Default::default(),
            level: "info".into(),
            indent: 2,
        }
    }
}

/// Describe the start of a subagent task
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SubagentStarted {
    pub index: i64,
    pub total: i64,
    pub prompt: String,
    pub model_label: String,
}

/// Describe a subagent status update
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SubagentStatusChanged {
    pub index: i64,
    pub message: String,
}

/// Describe the completion of a subagent task
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SubagentFinished {
    pub index: i64,
    pub result: Option<SubagentResult>,
}

/// Describe an incremental model stream chunk
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StreamChunkReceived {
    pub text: String,
    pub kind: String,
    pub message_id: Option<String>,
}

impl Default for StreamChunkReceived {
    fn default() -> Self {
        Self {
            text: Default::default(),
            kind: "text".into(),
            message_id: Default::default(),
        }
    }
}

/// Describe the start of an executor tool batch
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolBatchStarted {
    pub calls: Vec<ToolCall>,
}

/// Describe the completion of an executor tool batch
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ToolBatchFinished {}

/// Describe a factual change in agent round progress
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct RoundProgressEvent {
    /// Literal['start', 'continue', 'model', 'finish', 'waiting', 'stream', 'usage', 'calls', 'call_started', 'call_finished', 'retry', 'retry_cleared', 'subagent_usage', 'invalidate']
    pub kind: String,
    pub model: String,
    pub index: i64,
    pub text: String,
    pub usage: Option<JsonMap>,
    pub call: String,
    pub detail: String,
    pub attempt: i64,
    pub total: i64,
    pub error: String,
    pub names: Vec<String>,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cache_read_tokens: i64,
    pub outcome: Option<String>,
    pub router_id: String,
    pub provider_id: String,
}

impl Default for RoundProgressEvent {
    fn default() -> Self {
        Self {
            kind: Default::default(),
            model: Default::default(),
            index: 1,
            text: Default::default(),
            usage: Default::default(),
            call: Default::default(),
            detail: Default::default(),
            attempt: Default::default(),
            total: Default::default(),
            error: Default::default(),
            names: Default::default(),
            input_tokens: Default::default(),
            output_tokens: Default::default(),
            cache_read_tokens: Default::default(),
            outcome: Default::default(),
            router_id: Default::default(),
            provider_id: Default::default(),
        }
    }
}

/// Describe a stream lifecycle transition
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StreamLifecycleEvent {
    /// Literal['started', 'restarted', 'preview_reset', 'native_tools', 'finished', 'completed']
    pub kind: String,
    pub model: String,
    pub index: i64,
    pub text: String,
    pub reasoning: String,
    pub show_final: bool,
    pub cancelled: bool,
}

impl Default for StreamLifecycleEvent {
    fn default() -> Self {
        Self {
            kind: Default::default(),
            model: Default::default(),
            index: 1,
            text: Default::default(),
            reasoning: Default::default(),
            show_final: true,
            cancelled: Default::default(),
        }
    }
}

/// Describe partial native tool-call progress
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct NativeToolProgress {
    pub index: i64,
    pub name: String,
    pub arguments: String,
    pub finished: bool,
}

/// Request a status refresh
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct StatusRefreshRequested {}

/// Describe a change in agent activity
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ActivityChanged {
    pub activity: String,
}

/// Describe a received tool command
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ToolCommandReceived {
    pub call: ToolCall,
    pub subtitle: String,
    /// Literal['received', 'skipped_interrupted']
    pub outcome: String,
}

impl Default for ToolCommandReceived {
    fn default() -> Self {
        Self {
            call: Default::default(),
            subtitle: Default::default(),
            outcome: "received".into(),
        }
    }
}

/// Describe the start of a subagent run
#[derive(Clone, Default)]
pub struct SubagentRunStarted {
    pub run_id: String,
    pub tasks: Vec<SubagentTask>,
    pub model_labels: Vec<String>,
    pub controls: Vec<Arc<dyn SubagentControlPort>>,
    pub name: String,
    pub phased: bool,
    pub run_control: Option<Arc<dyn SubagentControlPort>>,
}

/// Describe a named workflow phase opening or closing
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WorkflowPhaseChanged {
    pub run_id: String,
    pub index: i64,
    pub name: String,
    pub active: bool,
}

/// Register an orchestrator-created worker in the active subagent run.
#[derive(Clone)]
pub struct SubagentWorkerRegistered {
    pub run_id: String,
    pub index: i64,
    pub label: String,
    pub role: String,
    pub phase: String,
    pub model_label: String,
    pub prompt: String,
    pub control: Arc<dyn SubagentControlPort>,
    pub task: Option<SubagentTask>,
}

/// Describe factual progress within a subagent run
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct SubagentProgressEvent {
    pub run_id: String,
    pub index: i64,
    /// Literal['queued', 'started', 'waiting', 'resumed', 'chunk', 'iteration', 'usage', 'tool_started', 'tool_finished', 'done', 'error']
    pub kind: String,
    pub text: String,
    pub iteration: i64,
    pub usage: Option<JsonMap>,
    pub call: Option<ToolCall>,
    pub result: Option<ToolResult>,
    #[serde(skip)]
    pub worktree: Option<std::path::PathBuf>,
    pub elapsed: f64,
    pub model_label: String,
}

/// Describe the completion of a subagent run
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SubagentRunFinished {
    pub run_id: String,
    pub results: Vec<SubagentResult>,
    /// Literal['ok', 'error', 'cancelled']
    pub status: String,
    pub error: String,
}

impl Default for SubagentRunFinished {
    fn default() -> Self {
        Self {
            run_id: Default::default(),
            results: Default::default(),
            status: "ok".into(),
            error: Default::default(),
        }
    }
}

/// Report the outcome of committing completed inspection data
#[derive(Clone, Debug, Default)]
pub struct SubagentRunArchiveCompleted {
    pub run_id: String,
    pub saved: bool,
    pub telegram: Vec<ArchiveReference>,
}

/// Describe a presentable application notice
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct AgentNotice {
    pub code: String,
    pub parameters: JsonMap,
    pub level: String,
    pub indent: i64,
}

impl Default for AgentNotice {
    fn default() -> Self {
        Self {
            code: Default::default(),
            parameters: Default::default(),
            level: "info".into(),
            indent: 2,
        }
    }
}

impl std::fmt::Debug for SubagentRunStarted {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SubagentRunStarted")
            .field("run_id", &self.run_id)
            .field("tasks", &self.tasks)
            .field("model_labels", &self.model_labels)
            .field("controls", &self.controls.len())
            .field("name", &self.name)
            .field("phased", &self.phased)
            .field("run_control", &self.run_control.is_some())
            .finish()
    }
}
impl std::fmt::Debug for SubagentWorkerRegistered {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SubagentWorkerRegistered")
            .field("run_id", &self.run_id)
            .field("index", &self.index)
            .field("label", &self.label)
            .field("role", &self.role)
            .field("phase", &self.phase)
            .field("model_label", &self.model_label)
            .field("prompt", &self.prompt)
            .field("task", &self.task)
            .finish_non_exhaustive()
    }
}
