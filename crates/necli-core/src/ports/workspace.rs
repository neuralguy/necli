use crate::models::workspace::AgentPreset;
use crate::models::workspace::MergeConflict;
use crate::models::workspace::WorkspaceHandoff;
use crate::models::workspace::WorkspaceLease;
use crate::models::workspace::WorkspaceOutcome;
use crate::models::workspace::WorkspaceRequest;
use indexmap::IndexMap;
use std::collections::HashSet;
use std::path::Path;
use std::path::PathBuf;

/// Capture file modification times and byte sizes for execution accounting
pub trait FileStateReader: Send + Sync {
    /// Return modification time in seconds and size in bytes or absence per path
    fn capture(
        &self,
        working_dir: &str,
        paths: &HashSet<String>,
    ) -> IndexMap<String, Option<(f64, i64)>>;
}

/// Define workspace lease acquisition, preparation, finalization, and release
pub trait WorkspaceProvisioner: Send + Sync {
    /// Acquires a workspace lease
    fn acquire(&self, request: WorkspaceRequest) -> Result<WorkspaceLease, String>;
    /// Return execution base and the currently published integration revision.
    /// Defaults: start_from='latest', require_existing=False
    fn resolve_handoff(
        &self,
        working_directory: &Path,
        start_from: &str,
        require_existing: bool,
    ) -> Result<WorkspaceHandoff, String>;
    /// Atomically publish a verified integration commit (compare-and-swap).
    fn publish_handoff(
        &self,
        working_directory: &Path,
        lease: &WorkspaceLease,
        handoff: &WorkspaceHandoff,
    ) -> Result<String, String>;
    /// Prepares one lease per task index and rolls back partial setup on failure
    /// Defaults: base_sha=None
    fn prepare(
        &self,
        working_directory: &Path,
        run_id: &str,
        count: i64,
        base_sha: Option<&str>,
    ) -> Result<Vec<WorkspaceLease>, String>;
    /// Create a dedicated integration branch/worktree, never in the user checkout.
    /// Defaults: base_sha=None
    fn create_integration(
        &self,
        working_directory: &Path,
        run_id: &str,
        slot: i64,
        base_sha: Option<&str>,
    ) -> Result<WorkspaceLease, String>;
    /// Check whether a previously recorded commit still descends from the execution base
    fn has_snapshot(
        &self,
        working_directory: &Path,
        base_sha: &str,
        snapshot_sha: &str,
    ) -> Result<bool, String>;
    /// Create an independent disposable review tree at the integrated commit.
    fn create_integration_review(
        &self,
        source: &WorkspaceLease,
        slot: i64,
    ) -> Result<WorkspaceLease, String>;
    /// Require all predecessors in committed history and no pending conflict.
    fn validate_integration(
        &self,
        lease: &WorkspaceLease,
        predecessors: &[WorkspaceLease],
    ) -> Result<(), String>;
    /// Rebase an untouched task worktree onto completed predecessor branches.
    fn inherit(
        &self,
        lease: &WorkspaceLease,
        predecessors: &[WorkspaceLease],
    ) -> Result<WorkspaceLease, String>;
    /// Detect writes in a retained worktree, excluding runtime-only symlinks.
    fn has_uncommitted_changes(&self, lease: &WorkspaceLease) -> Result<bool, String>;
    /// Commit successful or partially completed work without removing its worktree.
    fn checkpoint(
        &self,
        lease: &WorkspaceLease,
        prompt: &str,
        failed: bool,
    ) -> Result<WorkspaceOutcome, String>;
    /// Integrate completed implementation branches, or report a safe merge failure.
    fn merge_into_working_branch(
        &self,
        working_directory: &Path,
        leases: &[WorkspaceLease],
    ) -> Result<String, String>;
    /// Merge branch, leaving real conflicts open for model-assisted resolution.
    fn begin_merge(&self, directory: &Path, branch: &str) -> Result<Option<MergeConflict>, String>;
    /// Validate edited conflict paths and finish the in-progress merge.
    fn complete_merge(&self, conflict: &MergeConflict) -> Result<(), String>;
    /// Revert only the incomplete merge and keep earlier merged commits.
    fn abort_merge(&self, conflict: &MergeConflict) -> Result<(), String>;
    /// Report changed lines in the task workspace, relative to its starting revision.
    fn changed_ranges(
        &self,
        lease: &WorkspaceLease,
    ) -> Result<IndexMap<String, Vec<String>>, String>;
    /// Commits or summarizes workspace changes and cleans up the lease
    fn finalize(
        &self,
        lease: &WorkspaceLease,
        prompt: &str,
        failed: bool,
    ) -> Result<WorkspaceOutcome, String>;
    /// Releases a workspace lease
    fn release(&self, lease: &WorkspaceLease) -> Result<(), String>;
}

/// Define agent preset access and management
pub trait AgentPresetRepository: Send + Sync {
    /// Returns the repository-owned preset directory
    fn directory(&self) -> PathBuf;
    /// Lists available agent presets
    fn list(&self) -> Result<Vec<AgentPreset>, String>;
    /// Loads an agent preset by name
    fn load(&self, name: &str) -> Result<Option<AgentPreset>, String>;
    /// Writes and returns a new agent preset
    /// Defaults: model=None, provider=None, base='implement', effort='default', tools=None
    fn create(
        &self,
        name: &str,
        description: &str,
        body: &str,
        model: Option<&str>,
        provider: Option<&str>,
        base: &str,
        effort: &str,
        tools: Option<Vec<String>>,
    ) -> Result<AgentPreset, String>;
    /// Persist execution settings without changing role instructions
    /// Defaults: provider=None
    fn configure(
        &self,
        name: &str,
        model: Option<&str>,
        effort: &str,
        tools: Option<Vec<String>>,
        provider: Option<&str>,
    ) -> Result<AgentPreset, String>;
    /// Deletes a user preset and reports whether it existed
    fn remove(&self, name: &str) -> Result<bool, String>;
}
