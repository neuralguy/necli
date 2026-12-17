use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Describe a workspace acquisition request
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WorkspaceRequest {
    pub working_directory: PathBuf,
    pub isolate: bool,
    pub run_id: String,
    pub index: i64,
}

/// Record an acquired workspace
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WorkspaceLease {
    pub path: PathBuf,
    pub branch: String,
    pub run_id: String,
    pub index: i64,
    pub base_sha: String,
    pub snapshot_sha: String,
}

/// Record the finalized workspace change summary
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WorkspaceOutcome {
    pub commit_sha: String,
    pub commits_count: i64,
    pub files_changed: Vec<String>,
    pub diff_stat: String,
    pub has_changes: bool,
}

/// An in-progress Git merge whose conflicting paths need human/model edits.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct MergeConflict {
    pub directory: PathBuf,
    pub branch: String,
    pub paths: Vec<String>,
}

/// Describe a reusable agent preset
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct AgentPreset {
    pub name: String,
    pub description: String,
    pub body: String,
    pub model: Option<String>,
    pub path: Option<PathBuf>,
    pub base: String,
    pub effort: String,
    pub tools: Option<Vec<String>>,
    pub system: bool,
    pub provider: Option<String>,
}

impl Default for AgentPreset {
    fn default() -> Self {
        Self {
            name: Default::default(),
            description: Default::default(),
            body: Default::default(),
            model: Default::default(),
            path: Default::default(),
            base: "implement".into(),
            effort: "default".into(),
            tools: Default::default(),
            system: Default::default(),
            provider: Default::default(),
        }
    }
}

/// Snapshot of a project's integration pointer at the start of a swarm run.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct WorkspaceHandoff {
    pub base_sha: String,
    pub previous_sha: Option<String>,
    pub checkout_sha: String,
    pub r#ref: String,
}

/// Describe a workspace provisioning failure carrying a caller-presentable message
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WorkspaceSetupError(pub String);
impl std::fmt::Display for WorkspaceSetupError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for WorkspaceSetupError {}
impl From<String> for WorkspaceSetupError {
    fn from(message: String) -> Self {
        Self(message)
    }
}
