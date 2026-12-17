use crate::{
    core::ports::workspace::WorkspaceProvisioner,
    infrastructure::workspace::git::GitWorktreeProvisioner,
};
use std::sync::Arc;

/// Build the Git worktree workspace provisioner.
pub fn create_workspace_provisioner() -> Arc<dyn WorkspaceProvisioner> {
    Arc::new(GitWorktreeProvisioner::default())
}
