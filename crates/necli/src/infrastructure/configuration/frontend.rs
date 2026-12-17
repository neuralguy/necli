use super::{display, pinned};
use crate::core::ports::settings::SettingsPort;
use std::{collections::HashSet, sync::Arc};

#[derive(Default)]
pub struct PinnedSessionsAdapter;
impl PinnedSessionsAdapter {
    pub fn get_pinned(&self) -> HashSet<String> {
        pinned::get_pinned()
    }
    pub fn toggle(&self, sid: &str) -> Result<bool, String> {
        pinned::toggle(sid).map_err(|e| e.to_string())
    }
}

pub struct DisplaySettingsAdapter {
    settings: Arc<dyn SettingsPort>,
}
impl DisplaySettingsAdapter {
    pub fn new(settings: Arc<dyn SettingsPort>) -> Self {
        Self { settings }
    }
    pub fn get_full_blocks(&self, compact: bool) -> HashSet<String> {
        display::get_full_blocks(self.settings.as_ref(), compact)
    }
    pub fn is_block_full(&self, block_name: &str, compact: bool) -> bool {
        display::is_block_full(self.settings.as_ref(), block_name, compact)
    }
    pub fn set_full_blocks<S: AsRef<str>>(
        &self,
        compact: bool,
        blocks: impl IntoIterator<Item = S>,
    ) -> Result<(), String> {
        display::set_full_blocks(self.settings.as_ref(), compact, blocks)
    }
}
use crate::core::ports::frontend_settings::{DisplaySettings, PinnedSessions};
impl PinnedSessions for PinnedSessionsAdapter {
    fn get_pinned(&self) -> HashSet<String> {
        Self::get_pinned(self)
    }
    fn toggle(&self, sid: &str) -> Result<bool, String> {
        Self::toggle(self, sid)
    }
}
impl DisplaySettings for DisplaySettingsAdapter {
    fn get_full_blocks(&self, compact: bool) -> HashSet<String> {
        Self::get_full_blocks(self, compact)
    }
    fn is_block_full(&self, block_name: &str, compact: bool) -> bool {
        Self::is_block_full(self, block_name, compact)
    }
    fn set_full_blocks(&self, compact: bool, blocks: HashSet<String>) -> Result<(), String> {
        Self::set_full_blocks(self, compact, blocks)
    }
}
