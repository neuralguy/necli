use super::paths::SESSIONS_DIR;
use crate::infrastructure::persistence::session_db;
use rusqlite::TransactionBehavior;
use std::{collections::HashSet, io, path::Path};

pub(super) fn load_at(root: &Path) -> Result<HashSet<String>, String> {
    let conn = session_db::open(root)?;
    let mut stmt = conn
        .prepare("SELECT session FROM pins")
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], |row| row.get(0))
        .map_err(|e| e.to_string())?;
    rows.collect::<Result<_, _>>().map_err(|e| e.to_string())
}

pub fn get_pinned() -> HashSet<String> {
    load_at(&SESSIONS_DIR).unwrap_or_else(|error| {
        log::warn!("Pinned-session load failed: {error}");
        HashSet::new()
    })
}

pub fn toggle(sid: &str) -> io::Result<bool> {
    toggle_at(&SESSIONS_DIR, sid)
}

fn toggle_at(root: &Path, sid: &str) -> io::Result<bool> {
    let mut conn = session_db::open(root).map_err(io::Error::other)?;
    let tx = conn
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(io::Error::other)?;
    let pinned = tx
        .execute("DELETE FROM pins WHERE session = ?1", [sid])
        .map_err(io::Error::other)?
        == 0;
    if pinned {
        tx.execute("INSERT INTO pins (session) VALUES (?1)", [sid])
            .map_err(io::Error::other)?;
    }
    tx.commit().map_err(io::Error::other)?;
    Ok(pinned)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn concurrent_toggles_cancel_each_other() {
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().join("sessions");
        assert!(toggle_at(&root, "other").unwrap());
        let barrier = std::sync::Barrier::new(2);
        let (first, second) = std::thread::scope(|scope| {
            let toggle = || {
                barrier.wait();
                toggle_at(&root, "same").unwrap()
            };
            let first = scope.spawn(toggle);
            let second = scope.spawn(toggle);
            (first.join().unwrap(), second.join().unwrap())
        });
        assert_ne!(first, second);
        assert_eq!(load_at(&root).unwrap(), HashSet::from(["other".into()]));
    }
}
