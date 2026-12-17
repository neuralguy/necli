use super::session_notes::SessionNotesSource;
use crate::models::primitives::JsonMap;
use crate::models::session::SessionSearchResult;
use crate::models::session::SessionSnapshot;
use crate::models::session::SubagentRunArchive;
use chrono::NaiveDate;
use std::path::PathBuf;

/// Defines session snapshot persistence
pub trait SessionRepository: Send + Sync {
    /// Loads a snapshot by session identifier
    fn load(&self, session_id: &str) -> Result<Option<SessionSnapshot>, String>;
    /// Estimate stored history bytes without loading message contents
    fn history_size(&self, session_id: &str) -> Result<i64, String>;
    /// Persists a snapshot
    fn save(&self, snapshot: &SessionSnapshot) -> Result<Option<SessionSnapshot>, String>;
    /// Read one immutable archived payload without caching it
    fn read_payload(&self, session_id: &str, key: &str) -> Result<JsonMap, String>;
    /// Durably store immutable payloads and return their addresses in order
    fn archive_payloads(
        &self,
        session_id: &str,
        payloads: Vec<JsonMap>,
    ) -> Result<Vec<String>, String>;
    /// Durably append a nonempty batch and return its last journal position
    fn append_events(&self, session_id: &str, events: Vec<JsonMap>) -> Result<i64, String>;
    /// Publish a completed run's immutable details and final journal record
    fn append_subagent_run(
        &self,
        session_id: &str,
        run_id: &str,
        completion: JsonMap,
    ) -> Result<SubagentRunArchive, String>;
    /// Persist continuity notes from the active dialogue
    fn save_notes(&self, session_id: &str, session: &dyn SessionNotesSource) -> Result<(), String>;
    /// Rename a new session and return its authoritative identity
    fn rename(&self, session_id: &str, user_text: &str) -> Result<String, String>;
    /// Delete a persisted session
    fn delete(&self, session_id: &str) -> Result<(), String>;
    /// Return a repository-owned session location
    /// Defaults: create=False
    fn location(&self, session_id: &str, create: bool) -> Result<PathBuf, String>;
    /// Query persisted session summaries
    /// Defaults: limit=20, fast=False
    fn list_sessions(&self, limit: i64, fast: bool) -> Result<Vec<JsonMap>, String>;
    /// Search archived message text within inclusive local calendar dates
    fn search(
        &self,
        query: &str,
        exclude_session_id: &str,
        date_from: Option<NaiveDate>,
        date_to: Option<NaiveDate>,
        limit: i64,
        offset: i64,
    ) -> Result<SessionSearchResult, String>;
    /// Query persisted usage statistics
    /// Defaults: days=None
    fn get_statistics(&self, days: Option<i64>) -> Result<JsonMap, String>;
}
