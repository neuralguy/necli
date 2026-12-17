use crate::models::git::GitCommit;
use crate::models::git::GitError;
use crate::models::git::GitFile;
use crate::models::git::GitSnapshot;
use indexmap::IndexMap;

/// Read repository state and apply selected-file operations
pub trait GitRepository: Send + Sync {
    /// Read branch and changed-file state
    fn load_snapshot(&self, workdir: &str) -> Result<GitSnapshot, GitError>;
    /// Read one page of a changed-file diff
    /// Defaults: offset=0, limit=500
    fn file_diff(
        &self,
        workdir: &str,
        file: &GitFile,
        offset: i64,
        limit: i64,
    ) -> Result<String, GitError>;
    /// Read recent commit metadata
    /// Defaults: limit=100
    fn list_commits(&self, workdir: &str, limit: i64) -> Result<Vec<GitCommit>, GitError>;
    /// Read changed files and diffs for one commit
    fn commit_changes(
        &self,
        workdir: &str,
        sha: &str,
    ) -> Result<(Vec<GitFile>, IndexMap<String, String>), GitError>;
    /// Commit selected files and return the new identifier
    fn commit_files(
        &self,
        workdir: &str,
        files: &[GitFile],
        message: &str,
    ) -> Result<String, GitError>;
    /// Stash selected files
    fn stash_files(&self, workdir: &str, files: &[GitFile]) -> Result<String, GitError>;
    /// Reset to a selected commit
    /// Defaults: mode='mixed'
    fn reset_to_commit(&self, workdir: &str, sha: &str, mode: &str) -> Result<String, GitError>;
}
