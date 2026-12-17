use super::{
    agent_events::*,
    background::{BackgroundJobSnapshot, BackgroundJobState},
    streaming::{ModelEvent, ModelRetryAttempted, ModelRetryScheduled},
};
use serde::{Deserialize, Serialize};

/// Record context pruning facts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ContextPruned {
    pub feature: String,
    pub blocks: i64,
    pub saved_chars: i64,
}

/// Describe a background job lifecycle change
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BackgroundJobEvent {
    /// Literal['started', 'updated', 'detached']
    pub kind: String,
    pub job: BackgroundJobSnapshot,
}

/// Publish running job metadata so views can fetch output on demand
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BackgroundJobProgress {
    pub job: BackgroundJobState,
}

/// All concrete AgentEvent subtypes, tagged for exhaustive dispatch.
#[derive(Clone, Debug, Default)]
pub enum AgentEvent {
    /// The original base event may also be emitted directly.
    #[default]
    Base,
    Model(ModelEvent),
    ContextPruned(ContextPruned),
    BackgroundJobEvent(BackgroundJobEvent),
    BackgroundJobProgress(BackgroundJobProgress),
    ToolStarted(ToolStarted),
    ToolFinished(ToolFinished),
    ToolCheckpoint(ToolCheckpoint),
    ModelResponseReceived(ModelResponseReceived),
    TurnCompleted(TurnCompleted),
    HistoryArchived(HistoryArchived),
    PlanUpdated(PlanUpdated),
    StatusChanged(StatusChanged),
    SubagentStarted(SubagentStarted),
    SubagentStatusChanged(SubagentStatusChanged),
    SubagentFinished(SubagentFinished),
    StreamChunkReceived(StreamChunkReceived),
    ToolBatchStarted(ToolBatchStarted),
    ToolBatchFinished(ToolBatchFinished),
    RoundProgressEvent(RoundProgressEvent),
    StreamLifecycleEvent(StreamLifecycleEvent),
    NativeToolProgress(NativeToolProgress),
    StatusRefreshRequested(StatusRefreshRequested),
    ActivityChanged(ActivityChanged),
    ToolCommandReceived(ToolCommandReceived),
    SubagentRunStarted(SubagentRunStarted),
    WorkflowPhaseChanged(WorkflowPhaseChanged),
    SubagentWorkerRegistered(SubagentWorkerRegistered),
    SubagentProgressEvent(SubagentProgressEvent),
    SubagentRunFinished(SubagentRunFinished),
    SubagentRunArchiveCompleted(SubagentRunArchiveCompleted),
    AgentNotice(AgentNotice),
    ModelRetryScheduled(ModelRetryScheduled),
    ModelRetryAttempted(ModelRetryAttempted),
}

macro_rules! event_conversions {
    ($($kind:ident),* $(,)?) => {
        $(
            impl From<$kind> for AgentEvent {
                fn from(value: $kind) -> Self {
                    Self::$kind(value)
                }
            }
        )*
    };
}
event_conversions!(
    ContextPruned,
    BackgroundJobEvent,
    BackgroundJobProgress,
    ToolStarted,
    ToolFinished,
    ToolCheckpoint,
    ModelResponseReceived,
    TurnCompleted,
    HistoryArchived,
    PlanUpdated,
    StatusChanged,
    SubagentStarted,
    SubagentStatusChanged,
    SubagentFinished,
    StreamChunkReceived,
    ToolBatchStarted,
    ToolBatchFinished,
    RoundProgressEvent,
    StreamLifecycleEvent,
    NativeToolProgress,
    StatusRefreshRequested,
    ActivityChanged,
    ToolCommandReceived,
    SubagentRunStarted,
    WorkflowPhaseChanged,
    SubagentWorkerRegistered,
    SubagentProgressEvent,
    SubagentRunFinished,
    SubagentRunArchiveCompleted,
    AgentNotice,
    ModelRetryScheduled,
    ModelRetryAttempted,
);

impl From<ModelEvent> for AgentEvent {
    fn from(value: ModelEvent) -> Self {
        Self::Model(value)
    }
}
