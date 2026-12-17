use crate::models::session::CompressionBoundary;
use crate::models::session::Message;
use std::path::Path;

/// Expose the dialogue and compression used in continuity notes
pub trait SessionNotesSource: Send + Sync {
    fn title(&self) -> &str;
    /// Return the dialogue after the latest compression
    fn active_messages(&self) -> Vec<Message>;
    /// Return the most recent compression boundary
    fn latest_compression(&self) -> Option<CompressionBoundary>;
}

/// Read notes for first-message assembly
pub trait SessionNotesRepository: Send + Sync {
    /// Return the notes block for a session directory
    fn read(&self, session_dir: &Path) -> Result<String, String>;
}
