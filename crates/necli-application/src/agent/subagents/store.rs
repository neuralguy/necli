use necli_core::models::subagents::SubagentResult;
use std::future::Future;
use std::path::PathBuf;
use std::pin::Pin;
use std::sync::Arc;

/// Own scratch paths and completed task progress for one run
pub trait SubagentStore: Send + Sync {
    fn run_directory(&self) -> PathBuf;
    fn progress_path(&self) -> PathBuf;
    fn shared_path(&self) -> PathBuf;
    /// Create progress and shared scratch files
    fn initialize(&self, total: i64) -> Result<(), String>;
    /// Append one completed result
    fn append(
        &self,
        result: SubagentResult,
        total: i64,
    ) -> Pin<Box<dyn Future<Output = Result<(), String>> + Send + '_>>;
}

/// Create scratch persistence for one run identifier
pub trait SubagentStoreFactory: Send + Sync {
    /// Return a store with repository-owned paths
    fn call(&self, run_id: &str) -> Arc<dyn SubagentStore>;
}
