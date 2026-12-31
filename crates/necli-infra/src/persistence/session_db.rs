use super::session_journal::legacy_events;
use crate::infrastructure::configuration::paths::{child_name, direct_child_path};
use rusqlite::{params, Connection, OptionalExtension, TransactionBehavior};
use std::{fs, io, path::Path, time::Duration};

pub const FILE: &str = "sessions.sqlite3";
const SCHEMA: &str = "
CREATE TABLE sessions(id TEXT PRIMARY KEY, history BLOB NOT NULL, bytes INTEGER NOT NULL, summary TEXT, manifest INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1, updated REAL NOT NULL, indexed INTEGER NOT NULL DEFAULT 0);
CREATE INDEX recent ON sessions(updated DESC);
CREATE TABLE events(seq INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id) ON UPDATE CASCADE ON DELETE CASCADE, position INTEGER NOT NULL, kind TEXT NOT NULL, body BLOB NOT NULL, bytes INTEGER NOT NULL);
CREATE INDEX journal ON events(session,seq);
CREATE TABLE payloads(key TEXT PRIMARY KEY, body BLOB NOT NULL,bytes INTEGER NOT NULL);
CREATE TABLE refs(session TEXT, key TEXT REFERENCES payloads(key), PRIMARY KEY(session,key)) WITHOUT ROWID;
CREATE INDEX owners ON refs(key);
CREATE TRIGGER release_payload AFTER DELETE ON refs BEGIN DELETE FROM payloads WHERE key=old.key AND NOT EXISTS(SELECT 1 FROM refs WHERE key=old.key); END;
CREATE TABLE documents(session TEXT, kind TEXT, body TEXT NOT NULL, PRIMARY KEY(session,kind)) WITHOUT ROWID;
CREATE TABLE pins(session TEXT PRIMARY KEY);
CREATE TABLE messages(session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE ON UPDATE CASCADE, title TEXT, working_dir TEXT, message_id TEXT, role TEXT, timestamp REAL, content TEXT, folded_content TEXT);
CREATE INDEX messages_session ON messages(session_id);
PRAGMA user_version=1;";

pub(super) fn pack(bytes: &[u8]) -> io::Result<Vec<u8>> {
    zstd::bulk::compress(bytes, 1)
}

pub(super) fn unpack(bytes: &[u8]) -> io::Result<Vec<u8>> {
    zstd::decode_all(bytes)
}

pub(crate) fn split(dir: &Path) -> io::Result<(&Path, &str)> {
    let root = dir
        .parent()
        .ok_or_else(|| io::Error::other("Missing sessions root"))?;
    let id = dir
        .file_name()
        .and_then(|s| s.to_str())
        .and_then(child_name)
        .ok_or_else(|| io::Error::other("Invalid session directory"))?;
    if dir.is_symlink() {
        return Err(io::Error::other("Linked session directory"));
    }
    Ok((root, id))
}

pub(crate) fn open(root: &Path) -> Result<Connection, String> {
    connect(root).map_err(|e| format!("Session database {}: {e}", root.display()))
}

type Failure = Box<dyn std::error::Error + Send + Sync>;
fn connect(root: &Path) -> Result<Connection, Failure> {
    fs::create_dir_all(root)?;
    let path = direct_child_path(root, FILE).ok_or("Invalid database path")?;
    if !path.try_exists()? {
        let mut options = fs::OpenOptions::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        match options.create_new(true).write(true).open(&path) {
            Ok(_) => {
                #[cfg(windows)]
                super::windows_acl::secure_private_path(&path, false)?;
            }
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (),
            Err(e) => return Err(e.into()),
        }
    }
    let mut conn = Connection::open(&path)?;
    conn.busy_timeout(Duration::from_secs(30))?;
    conn.execute_batch("PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL;")?;
    let version = |db: &Connection| db.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0));
    if version(&conn)? == 0 {
        let _init = super::atomic::lock_file(
            direct_child_path(root, "sessions.lock").ok_or("Invalid initialization lock")?,
        )?;
        if version(&conn)? == 0 {
            let mode: String = conn.query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0))?;
            if mode != "wal" {
                return Err("WAL unavailable".into());
            }
            let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
            tx.execute_batch(SCHEMA)?;
            import(&tx, root)?;
            tx.commit()?;
        }
    }
    if version(&conn)? == 1 {
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if version(&tx)? == 1 {
            tx.execute_batch(
                "ALTER TABLE sessions ADD COLUMN stats_revision INTEGER NOT NULL DEFAULT 0;
                 CREATE TABLE session_usage(
                     session TEXT NOT NULL REFERENCES sessions(id) ON UPDATE CASCADE ON DELETE CASCADE,
                     ordinal INTEGER NOT NULL, timestamp REAL NOT NULL, kind TEXT NOT NULL,
                     model TEXT NOT NULL, input INTEGER NOT NULL, output INTEGER NOT NULL,
                     cache_read INTEGER NOT NULL, billed REAL NOT NULL,
                     PRIMARY KEY(session,ordinal)
                 ) WITHOUT ROWID;
                 CREATE INDEX usage_period ON session_usage(timestamp);
                 CREATE TABLE recovered_usage(
                     session TEXT PRIMARY KEY REFERENCES sessions(id) ON UPDATE CASCADE ON DELETE CASCADE,
                     summary TEXT NOT NULL
                 ) WITHOUT ROWID;
                 CREATE TRIGGER invalidate_usage AFTER UPDATE OF revision,summary ON sessions
                 BEGIN DELETE FROM recovered_usage WHERE session=new.id OR session=old.id; END;
                 PRAGMA user_version=2;",
            )?;
        }
        tx.commit()?;
    }
    if version(&conn)? == 2 {
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        if version(&tx)? == 2 {
            tx.execute_batch(
                "ALTER TABLE session_usage ADD COLUMN has_quote INTEGER NOT NULL DEFAULT 0;
                 ALTER TABLE session_usage ADD COLUMN quoted_cost REAL;
                 UPDATE sessions SET stats_revision=0;
                 PRAGMA user_version=3;",
            )?;
        }
        tx.commit()?;
    }
    if version(&conn)? != 3 {
        return Err("Unsupported session schema".into());
    }
    Ok(conn)
}

fn legacy(path: &Path) -> io::Result<Option<Vec<u8>>> {
    match path.symlink_metadata() {
        Ok(m) if m.is_file() => fs::read(path).map(Some),
        Ok(_) => Err(io::Error::other(format!(
            "Invalid session file: {}",
            path.display()
        ))),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn import(db: &Connection, root: &Path) -> Result<(), Failure> {
    if root.ends_with("sessions") {
        if let Some(bytes) = legacy(&root.with_file_name("pinned_sessions.json"))? {
            for id in serde_json::from_slice::<Vec<String>>(&bytes)? {
                db.execute("INSERT OR IGNORE INTO pins VALUES(?)", [id])?;
            }
        }
    }
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        if !entry.file_type()?.is_dir() {
            continue;
        }
        let dir = entry.path();
        let Ok((_, id)) = split(&dir) else { continue };
        if let Some(history) = legacy(&dir.join("history.json"))? {
            let summary = legacy(&dir.join("summary.json"))?
                .map(String::from_utf8)
                .transpose()?;
            let modified = entry
                .metadata()?
                .modified()?
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs_f64();
            db.execute(
                "INSERT INTO sessions(id,history,summary,updated,bytes) VALUES(?,?,?,?,?)",
                params![id, pack(&history)?, summary, modified, history.len()],
            )?;
            for event in legacy_events(&dir)? {
                let event = event?;
                let position = event["position"]
                    .as_i64()
                    .filter(|n| *n >= 0)
                    .ok_or_else(|| format!("Invalid journal position in {id}"))?;
                insert_event(db, id, &event, position)?;
            }
        }
        for (file, kind) in [(".plan.md", "plan"), ("session_notes.md", "notes")] {
            if let Some(body) = legacy(&dir.join(file))? {
                db.execute(
                    "INSERT INTO documents VALUES(?,?,?)",
                    params![id, kind, String::from_utf8(body)?],
                )?;
            }
        }
        let folder = dir.join("payloads");
        if !folder.is_dir() || folder.is_symlink() {
            continue;
        }
        for payload in fs::read_dir(folder)? {
            let payload = payload?;
            if !payload.file_type()?.is_file() {
                continue;
            }
            let key = payload
                .file_name()
                .into_string()
                .map_err(|_| "Invalid payload name")?;
            if !key.ends_with(".json") {
                continue;
            }
            let bytes = fs::read(payload.path())?;
            let packed = pack(&bytes)?;
            if db.execute(
                "INSERT OR IGNORE INTO payloads VALUES(?,?,?)",
                params![key, packed, bytes.len()],
            )? == 0
            {
                let existing: Vec<u8> =
                    db.query_row("SELECT body FROM payloads WHERE key=?", [&key], |r| {
                        r.get(0)
                    })?;
                let previous = unpack(&existing)?;
                if previous != bytes
                    && serde_json::from_slice::<serde_json::Value>(&previous)?
                        != serde_json::from_slice::<serde_json::Value>(&bytes)?
                {
                    return Err(format!("Conflicting payload {key}").into());
                }
            }
            db.execute("INSERT INTO refs VALUES(?,?)", params![id, key])?;
        }
    }
    Ok(())
}

pub(super) fn insert_event(
    db: &Connection,
    id: &str,
    event: &serde_json::Value,
    position: i64,
) -> io::Result<()> {
    let mut bytes = Vec::new();
    super::session_journal::write_line(&mut bytes, event, position)?;
    db.execute(
        "INSERT INTO events(session,position,kind,body,bytes) VALUES(?,?,?,?,?)",
        params![
            id,
            position,
            event["kind"].as_str().unwrap_or_default(),
            pack(&bytes)?,
            bytes.len()
        ],
    )
    .map_err(io::Error::other)?;
    Ok(())
}

pub(super) fn history(db: &Connection, id: &str) -> io::Result<Vec<u8>> {
    let bytes: Vec<u8> = db
        .query_row("SELECT history FROM sessions WHERE id=?", [id], |row| {
            row.get(0)
        })
        .map_err(io::Error::other)?;
    unpack(&bytes)
}

pub(super) fn revision(db: &Connection, id: &str) -> rusqlite::Result<Option<i64>> {
    db.query_row("SELECT revision FROM sessions WHERE id=?", [id], |r| {
        r.get(0)
    })
    .optional()
}

pub(super) fn remove(db: &Connection, id: &str) -> rusqlite::Result<()> {
    for table in ["refs", "documents", "pins"] {
        db.execute(&format!("DELETE FROM {table} WHERE session=?"), [id])?;
    }
    db.execute("DELETE FROM sessions WHERE id=?", [id])?;
    Ok(())
}
