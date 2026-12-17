//! Thread-safe on-disk LRU cache. Only paths and content identifiers stay in RAM.
use crate::core::ports::result_cache::ResultCachePort;
use indexmap::IndexMap;
use parking_lot::Mutex;
use sha2::{Digest, Sha256};
use std::{fs, io, path::PathBuf};
use tempfile::TempDir;

struct State {
    entries: IndexMap<String, PathBuf>,
    storage: Option<TempDir>,
}
pub struct ResultCache {
    state: Mutex<State>,
}
impl Default for ResultCache {
    fn default() -> Self {
        Self::new()
    }
}
impl ResultCache {
    pub fn try_new() -> io::Result<Self> {
        Ok(Self {
            state: Mutex::new(State {
                entries: IndexMap::new(),
                storage: Some(tempfile::tempdir()?),
            }),
        })
    }
    pub fn new() -> Self {
        Self::try_new().expect("Cannot create tool result cache")
    }
    pub fn try_store(&self, text: &str) -> io::Result<String> {
        let id = format!("{:x}", Sha256::digest(text.as_bytes()))[..10].to_owned();
        let mut state = self.state.lock();
        if let Some(path) = state.entries.shift_remove(&id) {
            state.entries.insert(id.clone(), path);
            return Ok(id);
        }
        let path = state
            .storage
            .as_ref()
            .ok_or_else(|| io::Error::other("Tool result cache closed"))?
            .path()
            .join(&id);
        fs::write(&path, text.as_bytes())?;
        state.entries.insert(id.clone(), path);
        if state.entries.len() > 200 {
            let (_, evicted) = state.entries.shift_remove_index(0).unwrap();
            fs::remove_file(evicted)?;
        }
        Ok(id)
    }
    pub fn try_get(&self, result_id: &str) -> io::Result<Option<String>> {
        let mut state = self.state.lock();
        let Some(path) = state.entries.get(result_id) else {
            return Ok(None);
        };
        let output = fs::read_to_string(path)?;
        let (id, path) = state.entries.shift_remove_entry(result_id).unwrap();
        state.entries.insert(id, path);
        Ok(Some(output))
    }
    pub fn try_close(&self) -> io::Result<()> {
        let mut state = self.state.lock();
        state.entries.clear();
        if let Some(dir) = state.storage.take() {
            dir.close()?
        }
        Ok(())
    }
    pub fn size(&self) -> usize {
        self.state.lock().entries.len()
    }
    pub fn storage_path(&self) -> Option<PathBuf> {
        self.state
            .lock()
            .storage
            .as_ref()
            .map(|dir| dir.path().to_owned())
    }
    pub fn entry_path(&self, id: &str) -> Option<PathBuf> {
        self.state.lock().entries.get(id).cloned()
    }
}
impl ResultCachePort for ResultCache {
    fn store(&self, text: &str) -> String {
        self.try_store(text).expect("Cannot store tool result")
    }
    fn get(&self, id: &str) -> Option<String> {
        self.try_get(id).expect("Cannot read tool result")
    }
    fn close(&self) {
        if let Err(e) = self.try_close() {
            log::warn!("Failed to clean up result cache: {e}")
        }
    }
}
