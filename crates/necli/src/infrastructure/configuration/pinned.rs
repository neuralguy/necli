use super::{
    super::persistence::atomic::{atomic_write_json, lock_file},
    paths::BASE_DIR,
};
use crate::core::model_mapper::value_text;
use parking_lot::Mutex;
use serde_json::Value;
use std::{
    collections::HashSet,
    fs, io,
    path::{Path, PathBuf},
    sync::LazyLock,
};

static PATH: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("pinned_sessions.json"));
static LOCK: Mutex<bool> = Mutex::new(false);

fn _load(path: &Path, load_failed: &mut bool) -> HashSet<String> {
    *load_failed = false;
    if !path.exists() {
        return HashSet::new();
    }
    let load = || -> io::Result<HashSet<String>> {
        let data: Value = serde_json::from_str(&fs::read_to_string(path)?)?;
        let items = data.as_array().ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidData, "root must be a JSON array")
        })?;
        Ok(items.iter().map(value_text).collect())
    };
    load().unwrap_or_else(|error| {
        *load_failed = true;
        log::warn!("Pinned-session load failed: {error}");
        HashSet::new()
    })
}

fn _save(path: &Path, load_failed: bool, ids: &HashSet<String>) -> bool {
    if load_failed {
        log::warn!(
            "Refusing to overwrite unreadable pinned-session file: {}",
            path.display()
        );
        return false;
    }
    let mut sorted: Vec<_> = ids.iter().collect();
    sorted.sort();
    if let Err(error) = atomic_write_json(path, &sorted) {
        log::warn!("Pinned-session save failed: {error}");
        return false;
    }
    true
}

pub fn get_pinned() -> HashSet<String> {
    _load(&PATH, &mut LOCK.lock())
}

pub fn toggle(sid: &str) -> io::Result<bool> {
    toggle_at(&PATH, sid)
}

fn toggle_at(path: &Path, sid: &str) -> io::Result<bool> {
    let mut failed = LOCK.lock();
    let _guard = lock_file(path.with_extension("lock"))?;
    let mut ids = _load(path, &mut failed);
    if *failed {
        return Ok(ids.contains(sid));
    }
    if ids.remove(sid) {
        return Ok(!_save(path, *failed, &ids));
    }
    ids.insert(sid.to_string());
    Ok(_save(path, *failed, &ids))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_sort_an_unreadable_file_is_not_overwritten() -> io::Result<()> {
        let temp = tempfile::tempdir()?;
        let path = temp.path().join("pins.json");
        assert!(toggle_at(&path, "b")?);
        assert!(toggle_at(&path, "a")?);
        assert_eq!(fs::read_to_string(&path)?, "[\n  \"a\",\n  \"b\"\n]");
        assert!(!toggle_at(&path, "b")?);
        fs::write(&path, "{")?;
        assert!(!toggle_at(&path, "c")?);
        assert_eq!(fs::read_to_string(&path)?, "{");
        Ok(())
    }
}
