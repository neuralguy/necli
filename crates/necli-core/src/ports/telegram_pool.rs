use crate::models::telegram::TelegramBot;
use crate::models::telegram::TelegramOwner;
use crate::models::telegram::TelegramPoolEntry;
use indexmap::IndexMap;
use std::sync::Arc;

/// Hold exclusive ownership until all bot operations have finished
pub trait TelegramLease: Send + Sync {
    fn bot(&self) -> TelegramBot;
    /// Publish the transport state while ownership is held
    fn set_state(&self, state: &str) -> Result<(), String>;
    /// Update the authorized chat while an idle reservation is held
    fn set_chat_id(&self, chat_id: i64) -> Result<(), String>;
    /// Release the reservation without deleting its lock file
    fn release(&self) -> Result<(), String>;
}

/// Persist the shared catalog and coordinate independent processes
pub trait TelegramPoolRepository: Send + Sync {
    /// Read session identities and automatic naming flags by thread
    fn topics(
        &self,
        bot_id: i64,
        chat_id: i64,
        workdir: &str,
    ) -> Result<IndexMap<i64, (String, bool)>, String>;
    /// Assign a session to a thread or remove the association
    fn bind_topic(
        &self,
        bot_id: i64,
        chat_id: i64,
        workdir: &str,
        thread: i64,
        session_id: Option<&str>,
        automatic: bool,
    ) -> Result<(), String>;
    /// Read a fresh catalog with live ownership information
    fn list_bots(&self) -> Result<Vec<TelegramPoolEntry>, String>;
    /// Insert or update a bot only while it is unowned
    fn save(&self, bot: TelegramBot) -> Result<(), String>;
    /// Remove an unowned bot from the catalog
    fn delete(&self, bot_id: i64) -> Result<(), String>;
    /// Atomically reserve a catalog bot or report contention
    fn acquire(
        &self,
        bot_id: i64,
        owner: TelegramOwner,
    ) -> Result<Option<Arc<dyn TelegramLease>>, String>;
    /// Import the previous single-bot configuration exactly once
    fn migrate(&self, bot: Option<TelegramBot>) -> Result<(), String>;
}
