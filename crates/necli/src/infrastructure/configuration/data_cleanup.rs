//! Runtime retention. Damaged histories, unreadable pins and live journals
//! are deliberately not interpreted as evidence that data is disposable.
use super::{
    super::persistence::{session_journal::lock_journal, sessions::retention::Removal},
    paths::BASE_DIR,
};
use crate::core::model_mapper::value_text;
use serde_json::Value;
use std::{
    cmp::Reverse,
    collections::HashSet,
    fs, io,
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
pub const DAY: u64 = 24 * 60 * 60;
pub fn maybe_cleanup() {
    if !BASE_DIR.is_dir() || _ran_recently(&BASE_DIR) {
        return;
    }
    match run_cleanup() {
        Ok(bytes) => {
            _touch_marker(&BASE_DIR);
            if bytes != 0 {
                log::info!("Runtime data cleanup freed approximately {}", _human(bytes));
            }
        }
        Err(e) => log::warn!("Runtime data cleanup failed: {e}"),
    }
}
pub fn run_cleanup() -> io::Result<u64> {
    run_cleanup_at(&BASE_DIR)
}
pub fn run_cleanup_at(base: &Path) -> io::Result<u64> {
    let mut freed = _clean_empty_sessions(base)?;
    freed += _clean_sessions(base)?;
    freed += _clean_runs(base, "subagents", 14)?;
    for folder in ["clipboard_images", "uploads"] {
        freed += _clean_temp_files(base, folder, 7)?;
    }
    Ok(freed)
}
fn children(base: &Path) -> io::Result<Vec<PathBuf>> {
    if !base.is_dir() || base.is_symlink() {
        return Ok(vec![]);
    }
    fs::read_dir(base)?
        .map(|e| e.map(|entry| entry.path()))
        .collect()
}
fn filename(path: &Path) -> String {
    path.file_name()
        .unwrap_or_default()
        .to_string_lossy()
        .to_string()
}
fn _clean_empty_sessions(root: &Path) -> io::Result<u64> {
    let base = root.join("sessions");
    if !base.is_dir() {
        return Ok(0);
    }
    let Some(pins) = _pinned_session_ids(root) else {
        log::warn!("data_cleanup: skipped empty-session cleanup because pins are unreadable");
        return Ok(0);
    };
    let mut freed = 0;
    for child in children(&base)? {
        if !child.is_dir() || child.is_symlink() || pins.contains(&filename(&child)) {
            continue;
        }
        freed += remove_if_permitted(&child, Removal::Unused);
    }
    Ok(freed)
}

fn remove_if_permitted(path: &Path, reason: Removal) -> u64 {
    // Don't create locks in unrelated directories. Recheck after acquiring
    // the same lock as append/save to catch a newly recorded turn.
    if !reason.permitted(path) {
        return 0;
    }
    let Ok(_lock) = lock_journal(path) else {
        return 0;
    };
    if reason.permitted(path) {
        _rmtree(path)
    } else {
        0
    }
}

pub fn _is_empty_session_dir(path: &Path) -> bool {
    Removal::Unused.permitted(path)
}

fn _clean_sessions(root: &Path) -> io::Result<u64> {
    let base = root.join("sessions");
    if !base.is_dir() {
        return Ok(0);
    }
    let Some(pins) = _pinned_session_ids(root) else {
        log::warn!("data_cleanup: skipped session cleanup because pins are unreadable");
        return Ok(0);
    };
    let mut entries = children(&base)?
        .into_iter()
        .filter(|p| p.is_dir() && !p.is_symlink())
        .filter_map(|path| Some((path.metadata().ok()?.modified().ok()?, path)))
        .collect::<Vec<_>>();
    entries.sort_by_key(|(modified, _)| Reverse(*modified));
    let cutoff = SystemTime::now() - Duration::from_secs(14 * DAY);
    let mut freed = 0;
    for (modified, path) in entries.into_iter().skip(100) {
        if pins.contains(&filename(&path)) || modified >= cutoff {
            continue;
        }
        freed += remove_if_permitted(&path, Removal::Expired);
    }
    Ok(freed)
}
pub fn _pinned_session_ids(root: &Path) -> Option<HashSet<String>> {
    let path = root.join("pinned_sessions.json");
    match fs::read(&path)
        .and_then(|bytes| serde_json::from_slice::<Value>(&bytes).map_err(Into::into))
    {
        Ok(Value::Array(items)) => Some(items.iter().map(value_text).collect()),
        Ok(_) => {
            log::warn!(
                "Preserving sessions because {} is not a JSON array",
                path.display()
            );
            None
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound && !path.is_symlink() => Some(HashSet::new()),
        Err(e) => {
            log::warn!("Preserving sessions because pins are unreadable: {e}");
            None
        }
    }
}
fn _clean_runs(base: &Path, name: &str, max_age_days: u64) -> io::Result<u64> {
    let cutoff = SystemTime::now() - Duration::from_secs(max_age_days * DAY);
    let mut freed = 0;
    for child in children(&base.join(name))? {
        if !child
            .metadata()
            .and_then(|m| m.modified())
            .is_ok_and(|t| t < cutoff)
        {
            continue;
        }
        freed += if child.is_dir() {
            _rmtree(&child)
        } else {
            _unlink(&child)
        };
    }
    Ok(freed)
}
fn _clean_temp_files(base: &Path, name: &str, max_age_days: u64) -> io::Result<u64> {
    let cutoff = SystemTime::now() - Duration::from_secs(max_age_days * DAY);
    let mut freed = 0;
    for child in children(&base.join(name))? {
        if !child
            .metadata()
            .and_then(|m| m.modified())
            .is_ok_and(|t| t < cutoff)
        {
            continue;
        }
        freed += if child.is_file() {
            _unlink(&child)
        } else {
            _rmtree(&child)
        };
    }
    Ok(freed)
}
fn _ran_recently(root: &Path) -> bool {
    root.join(".last_cleanup")
        .metadata()
        .and_then(|m| m.modified())
        .is_ok_and(|modified| modified > SystemTime::now() - Duration::from_secs(DAY))
}
fn _touch_marker(root: &Path) {
    let marker = root.join(".last_cleanup");
    if marker.is_symlink() {
        return;
    }
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    if let Err(e) = fs::write(marker, stamp.to_string()) {
        log::warn!("Cleanup marker write failed: {e}")
    }
}
fn _dir_size(path: &Path) -> u64 {
    let Ok(items) = fs::read_dir(path) else {
        return 0;
    };
    items
        .flatten()
        .map(|entry| {
            let p = entry.path();
            if p.is_dir() {
                if p.is_symlink() {
                    0
                } else {
                    _dir_size(&p)
                }
            } else {
                fs::symlink_metadata(p).map(|m| m.len()).unwrap_or_default()
            }
        })
        .sum()
}
fn _rmtree(path: &Path) -> u64 {
    if path.is_symlink() {
        return 0;
    }
    let size = _dir_size(path);
    if let Err(e) = fs::remove_dir_all(path) {
        log::warn!(
            "Runtime directory removal failed for {}: {e}",
            path.display()
        );
        return 0;
    }
    size
}
fn _unlink(path: &Path) -> u64 {
    let size = fs::symlink_metadata(path)
        .map(|m| m.len())
        .unwrap_or_default();
    if let Err(e) = fs::remove_file(path) {
        if e.kind() != io::ErrorKind::NotFound {
            log::warn!("Runtime file removal failed for {}: {e}", path.display());
            return 0;
        }
    }
    size
}
pub fn _human(n: u64) -> String {
    let mut value = n as f64;
    for unit in ["B", "KB", "MB", "GB"] {
        if value < 1024.0 || unit == "GB" {
            return if unit == "B" {
                format!("{value:.0}{unit}")
            } else {
                format!("{value:.1}{unit}")
            };
        }
        value /= 1024.;
    }
    format!("{value:.1}GB")
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserve_pins_bad_histories_and_live_logs() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let root = d.path();
        let base = root.join("sessions");
        for name in ["empty", "pinned", "corrupt", "live", "compressed", "user"] {
            fs::create_dir_all(base.join(name))?;
        }
        fs::write(base.join("corrupt/history.json"), "{")?;
        fs::write(base.join("live/journal.jsonl"), "in progress")?;
        fs::write(
            base.join("compressed/history.json"),
            r#"{"compressed_stats":{"messages":1}}"#,
        )?;
        fs::write(
            base.join("user/history.json"),
            r#"{"messages":[{"role":"user"}]}"#,
        )?;
        let pins = root.join("pinned_sessions.json");
        fs::write(&pins, "!")?;
        run_cleanup_at(root)?;
        assert_eq!(children(&base)?.len(), 6);
        fs::write(&pins, r#"["pinned"]"#)?;
        run_cleanup_at(root)?;
        assert_eq!(children(&base)?.len(), 5);
        assert!(!base.join("empty").exists());
        assert_eq!(_human(1024), "1.0KB");
        Ok(())
    }
}
