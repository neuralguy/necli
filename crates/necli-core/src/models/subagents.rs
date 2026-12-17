use super::primitives::JsonValue;
use super::workspace::AgentPreset;
use indexmap::IndexMap;
use serde::{Deserialize, Serialize};

/// Describe the request, execution settings, and dependencies of one subagent task
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SubagentTask {
    pub prompt: String,
    pub role: String,
    pub model: Option<String>,
    pub provider: Option<String>,
    pub preset: Option<String>,
    pub preset_snapshot: Option<AgentPreset>,
    pub depends_on: Vec<i64>,
    pub phase: Option<String>,
    pub label: Option<String>,
    pub model_route: Option<String>,
    pub include_dependency_context: bool,
    pub acceptance: Vec<String>,
    pub phase_index: i64,
    pub brief: String,
    pub effort: String,
    pub code: bool,
    pub schema: Option<JsonValue>,
}

impl Default for SubagentTask {
    fn default() -> Self {
        Self {
            prompt: Default::default(),
            role: Default::default(),
            model: Some("default".into()),
            provider: Some("default".into()),
            preset: Default::default(),
            preset_snapshot: Default::default(),
            depends_on: Default::default(),
            phase: Default::default(),
            label: Default::default(),
            model_route: Default::default(),
            include_dependency_context: Default::default(),
            acceptance: Default::default(),
            phase_index: Default::default(),
            brief: Default::default(),
            effort: "default".into(),
            code: Default::default(),
            schema: Default::default(),
        }
    }
}

/// Record one subagent task outcome, execution metrics, and workspace metadata
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct SubagentResult {
    pub task_index: i64,
    pub response: String,
    pub iterations: i64,
    pub elapsed: f64,
    pub error: Option<String>,
    pub model_label: String,
    pub phase: String,
    pub label: String,
    pub branch: Option<String>,
    pub worktree_path: Option<String>,
    pub commit_sha: Option<String>,
    pub commits_count: i64,
    pub files_changed: Vec<String>,
    pub diff_stat: String,
    pub has_changes: bool,
    pub status: String,
    pub changed_ranges: IndexMap<String, Vec<String>>,
    pub tokens: i64,
    pub verdict: Option<String>,
    pub criterion_results: IndexMap<String, String>,
    pub output: JsonValue,
}

impl Default for SubagentResult {
    fn default() -> Self {
        Self {
            task_index: Default::default(),
            response: Default::default(),
            iterations: Default::default(),
            elapsed: Default::default(),
            error: Default::default(),
            model_label: Default::default(),
            phase: Default::default(),
            label: Default::default(),
            branch: Default::default(),
            worktree_path: Default::default(),
            commit_sha: Default::default(),
            commits_count: Default::default(),
            files_changed: Default::default(),
            diff_stat: Default::default(),
            has_changes: Default::default(),
            status: "ok".into(),
            changed_ranges: Default::default(),
            tokens: Default::default(),
            verdict: Default::default(),
            criterion_results: Default::default(),
            output: Default::default(),
        }
    }
}
