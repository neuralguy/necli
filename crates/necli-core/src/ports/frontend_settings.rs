use std::collections::HashSet;

/// Allowed values: ask, allow, deny.
pub type PermissionDecisionValue = String;
/// Allowed values: session, process, forever.
pub type PermissionScope = String;

/// Read and manage scoped permission decisions
pub trait PermissionSettings: Send + Sync {
    /// Read the effective decision for a tool
    fn get_decision(&self, tool: &str) -> PermissionDecisionValue;
    /// Read the scope of an effective decision
    fn get_scope(&self, tool: &str) -> Option<PermissionScope>;
    /// Write one scoped permission decision
    fn set_decision(&self, tool: &str, decision: &str, scope: &str) -> Result<(), String>;
    /// Reset one tool to confirmation without changing other tools
    fn reset_tool(&self, tool: &str) -> Result<(), String>;
    /// Clear session-scoped decisions
    fn reset_session(&self) -> Result<(), String>;
    /// Clear every permission scope
    fn reset_all(&self) -> Result<(), String>;
}

/// Read and toggle pinned session identifiers
pub trait PinnedSessions: Send + Sync {
    /// Return the pinned identifiers
    fn get_pinned(&self) -> HashSet<String>;
    /// Toggle one identifier and return its new state
    fn toggle(&self, sid: &str) -> Result<bool, String>;
}

/// Fallbacks for readers without a UI profile. An explicit empty list
/// deliberately disables every expanded block, even these defaults.
pub const DEFAULT_COMPACT_BLOCKS: [&str; 3] = ["compress_history", "patch_file", "create_file"];
pub const DEFAULT_DIFF_MODE: &str = "side_by_side";

/// Read and manage full-output block preferences
pub trait DisplaySettings: Send + Sync {
    /// Return blocks displayed in full
    fn get_full_blocks(&self, compact: bool) -> HashSet<String>;
    /// Report whether one block is displayed in full
    fn is_block_full(&self, block_name: &str, compact: bool) -> bool;
    /// Persist the selected full-output blocks
    fn set_full_blocks(&self, compact: bool, blocks: HashSet<String>) -> Result<(), String>;
}
