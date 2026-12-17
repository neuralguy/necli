//! SQLite is a derived index only. One corrupt source may yield a warning;
//! a database error must abort the complete refresh, not freeze partial rows.
use super::{
    _first_user_message_title, _read_archive, direct_child_path, err, list_dirs, local_timestamp,
    map, name, parent, recover_history, text, JsonSessionRepository,
};
use crate::core::models::session::{SessionSearchMatch, SessionSearchResult};
use chrono::{Local, NaiveDate, TimeZone};
use rusqlite::{params, Connection, Transaction, TransactionBehavior};
use std::{
    collections::HashMap,
    fs::{self, Metadata},
    io,
    path::{Path, PathBuf},
    time::{Duration, UNIX_EPOCH},
};
use unicode_casefold::UnicodeCaseFold;

const SCHEMA: &str = "
    CREATE TABLE IF NOT EXISTS archives (
        session_id TEXT PRIMARY KEY, mtime_ns INTEGER, size INTEGER, error TEXT
    );
    CREATE TABLE IF NOT EXISTS archive_sources (
        session_id TEXT PRIMARY KEY, journal_mtime_ns INTEGER,
        journal_size INTEGER, payloads_mtime_ns INTEGER
    );
    CREATE TABLE IF NOT EXISTS messages (
        session_id TEXT, title TEXT, working_dir TEXT, history_path TEXT, message_id TEXT,
        role TEXT, timestamp REAL, content TEXT, folded_content TEXT
    );
    CREATE INDEX IF NOT EXISTS messages_session ON messages(session_id);
";

/// Keep individual stamps: max(history, journal) hides a same-size edit
/// to the older file. The side table keeps existing index files readable.
#[derive(PartialEq, Eq)]
struct Signature {
    modified: i64,
    size: i64,
    journal_modified: Option<i64>,
    journal_size: Option<i64>,
    payloads_modified: Option<i64>,
}

fn modified_ns(info: &Metadata) -> io::Result<i64> {
    let nanos = match info.modified()?.duration_since(UNIX_EPOCH) {
        Ok(age) => age.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    i64::try_from(nanos).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))
}

fn optional_source(path: &Path, expected: fn(&Metadata) -> bool) -> io::Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(info) if expected(&info) => Ok(Some(info)),
        Ok(_) => Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid archive source",
        )),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

impl Signature {
    fn read(path: &Path) -> io::Result<Self> {
        let history = path.symlink_metadata()?;
        if !history.is_file() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid history file",
            ));
        }
        let directory = parent(path);
        let journal = optional_source(&directory.join("journal.jsonl"), Metadata::is_file)?;
        let payloads = optional_source(&directory.join("payloads"), Metadata::is_dir)?;
        Ok(Self {
            modified: modified_ns(&history)?,
            size: history.len() as i64,
            journal_modified: journal.as_ref().map(modified_ns).transpose()?,
            journal_size: journal.as_ref().map(|m| m.len() as i64),
            payloads_modified: payloads.as_ref().map(modified_ns).transpose()?,
        })
    }

    fn store(&self, tx: &Transaction<'_>, id: &str, warning: &str) -> rusqlite::Result<()> {
        tx.execute(
            "INSERT OR REPLACE INTO archives (session_id, mtime_ns, size, error) VALUES (?, ?, ?, ?)",
            params![id, self.modified, self.size, warning],
        )?;
        tx.execute(
            "INSERT OR REPLACE INTO archive_sources
                (session_id, journal_mtime_ns, journal_size, payloads_mtime_ns) VALUES (?, ?, ?, ?)",
            params![id, self.journal_modified, self.journal_size, self.payloads_modified],
        )?;
        Ok(())
    }
}

struct CachedArchive {
    signature: Signature,
    warning: String,
}

fn cached_archives(tx: &Transaction<'_>) -> rusqlite::Result<HashMap<String, CachedArchive>> {
    let mut statement = tx.prepare(
        "SELECT a.session_id, a.mtime_ns, a.size, a.error,
                s.journal_mtime_ns, s.journal_size, s.payloads_mtime_ns
         FROM archives AS a LEFT JOIN archive_sources AS s USING (session_id)",
    )?;
    let archives = statement.query_map([], |row| {
        let signature = Signature {
            modified: row.get(1)?,
            size: row.get(2)?,
            journal_modified: row.get(4)?,
            journal_size: row.get(5)?,
            payloads_modified: row.get(6)?,
        };
        let archive = CachedArchive {
            signature,
            warning: row.get(3)?,
        };
        Ok((row.get(0)?, archive))
    })?;
    archives.collect()
}

fn forget(tx: &Transaction<'_>, id: &str) -> rusqlite::Result<()> {
    tx.execute("DELETE FROM messages WHERE session_id = ?", [id])?;
    tx.execute("DELETE FROM archive_sources WHERE session_id = ?", [id])?;
    tx.execute("DELETE FROM archives WHERE session_id = ?", [id])?;
    Ok(())
}

enum IndexError {
    Archive(String),
    Payload(String),
    Database(rusqlite::Error),
}

impl From<String> for IndexError {
    fn from(error: String) -> Self {
        Self::Archive(error)
    }
}

impl From<rusqlite::Error> for IndexError {
    fn from(error: rusqlite::Error) -> Self {
        Self::Database(error)
    }
}

fn index_history(
    connection: &Connection,
    path: &Path,
    repo: &JsonSessionRepository,
) -> Result<(), IndexError> {
    let directory = parent(path);
    let (data, events, _) = _read_archive(directory, true)?;
    if !data.is_object() || !data["messages"].is_array() {
        return Err(IndexError::Archive(
            "history must contain a messages array".into(),
        ));
    }
    let data = recover_history(&events, data).map_err(err)?;
    let payloads = repo.payloads();
    let id = name(directory);
    let messages = super::arr(&data["messages"]);
    let title = _first_user_message_title(messages, text(&data["title"]));
    let mut statement = connection.prepare(
        "INSERT INTO messages
            (session_id, title, working_dir, history_path, message_id, role, timestamp, content, folded_content)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )?;
    // Stream one lazy payload at a time; the savepoint handles late decode errors.
    for raw in messages {
        let message = payloads.decode_message(&id, map(raw)?)?;
        if !matches!(message.role.as_str(), "user" | "assistant") {
            continue;
        }
        if local_timestamp(message.timestamp).is_none() {
            return Err(IndexError::Archive("timestamp out of range".into()));
        }
        let content = message.content().map_err(IndexError::Payload)?;
        statement.execute(params![
            id,
            title,
            text(&data["working_dir"]),
            path.to_string_lossy(),
            message.id,
            message.role,
            message.timestamp,
            content,
            content.case_fold().collect::<String>(),
        ])?;
    }
    Ok(())
}

fn refresh(
    tx: &mut Transaction<'_>,
    repo: &JsonSessionRepository,
    directories: Vec<PathBuf>,
    exclude: &str,
) -> rusqlite::Result<Vec<String>> {
    tx.execute_batch(SCHEMA)?;
    let mut cached = cached_archives(tx)?;
    cached.remove(exclude);
    let mut warnings = Vec::new();
    for directory in directories {
        let id = name(&directory);
        if id == exclude {
            continue;
        }
        let previous = cached.remove(&id);
        let path = directory.join("history.json");
        let signature = match Signature::read(&path) {
            Ok(signature) => signature,
            Err(error) => {
                let class = match error.kind() {
                    io::ErrorKind::NotFound => "FileNotFoundError",
                    io::ErrorKind::PermissionDenied => "PermissionError",
                    _ => "OSError",
                };
                warnings.push(format!("{}: {class}: {error}", path.display()));
                forget(tx, &id)?;
                continue;
            }
        };
        if let Some(archive) = previous.filter(|old| old.signature == signature) {
            if !archive.warning.is_empty() {
                warnings.push(archive.warning);
            }
            continue;
        }

        tx.execute("DELETE FROM messages WHERE session_id = ?", [&id])?;
        let batch = tx.savepoint()?;
        match index_history(&batch, &path, repo) {
            Ok(()) => {
                batch.commit()?;
                signature.store(tx, &id, "")?;
            }
            Err(IndexError::Database(error)) => return Err(error),
            Err(IndexError::Payload(error)) => {
                // A missing file can be restored without touching the manifest.
                batch.finish()?;
                forget(tx, &id)?;
                warnings.push(format!("{}: ValueError: {error}", path.display()));
            }
            Err(IndexError::Archive(error)) => {
                // finish() rolls back uncommitted rows and releases the savepoint.
                batch.finish()?;
                let class = if error.contains(" at line ") {
                    "JSONDecodeError"
                } else {
                    "ValueError"
                };
                let warning = format!("{}: {class}: {error}", path.display());
                signature.store(tx, &id, &warning)?;
                warnings.push(warning);
            }
        }
    }
    for id in cached.keys() {
        forget(tx, id)?;
    }
    Ok(warnings)
}

fn date_bound(date: NaiveDate, end: bool) -> Result<f64, String> {
    let local = if end {
        date.and_hms_micro_opt(23, 59, 59, 999999)
    } else {
        date.and_hms_opt(0, 0, 0)
    }
    .ok_or("invalid local date")?;
    let dt = Local
        .from_local_datetime(&local)
        .earliest()
        .ok_or("date out of range")?;
    Ok(dt.timestamp_micros() as f64 / 1e6)
}

struct Query<'a> {
    phrase: String,
    exclude: &'a str,
    start: Option<f64>,
    end: Option<f64>,
    limit: i64,
    offset: i64,
}

impl Query<'_> {
    fn run(
        &self,
        repo: &JsonSessionRepository,
        path: &Path,
        directories: Vec<PathBuf>,
    ) -> rusqlite::Result<SessionSearchResult> {
        let mut connection = Connection::open(path)?;
        connection.busy_timeout(Duration::from_secs(30))?;
        let mut tx = connection.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let warnings = refresh(&mut tx, repo, directories, self.exclude)?;
        let mut statement = tx.prepare(
            "SELECT session_id, title, working_dir, history_path, message_id, role, timestamp,
                    content, instr(folded_content, ?1) - 1
             FROM messages
             WHERE session_id != ?2 AND instr(folded_content, ?1) > 0
                AND (?3 IS NULL OR timestamp >= ?3)
                AND (?4 IS NULL OR timestamp <= ?4)
             ORDER BY timestamp DESC, session_id DESC, message_id DESC
             LIMIT ?5 OFFSET ?6",
        )?;
        let rows = statement.query_map(
            params![
                self.phrase,
                self.exclude,
                self.start,
                self.end,
                self.limit.saturating_add(1),
                self.offset
            ],
            |row| {
                Ok(SessionSearchMatch {
                    session_id: row.get(0)?,
                    title: row.get(1)?,
                    working_dir: row.get(2)?,
                    history_path: row.get(3)?,
                    message_id: row.get(4)?,
                    role: row.get(5)?,
                    timestamp: row.get(6)?,
                    snippet: _search_excerpt(&row.get::<_, String>(7)?, row.get(8)?),
                })
            },
        )?;
        let mut matches = rows.collect::<rusqlite::Result<Vec<_>>>()?;
        drop(statement);
        tx.commit()?;
        let has_more = matches.len() as i64 > self.limit;
        let length = if self.limit < 0 {
            (matches.len() as i64 + self.limit).max(0)
        } else {
            self.limit
        };
        matches.truncate(usize::try_from(length).unwrap_or(usize::MAX));
        Ok(SessionSearchResult {
            matches,
            has_more,
            warnings,
        })
    }
}

pub(super) fn query(
    repo: &JsonSessionRepository,
    query: &str,
    exclude: &str,
    date_from: Option<NaiveDate>,
    date_to: Option<NaiveDate>,
    limit: i64,
    offset: i64,
) -> Result<SessionSearchResult, String> {
    let mut directories = match list_dirs(&repo.root) {
        Ok(dirs) => dirs,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(SessionSearchResult::default()),
        Err(e) => return Err(err(e)),
    };
    directories.sort();
    let path = direct_child_path(&repo.root, "search.sqlite3")
        .ok_or("Session search index failed: invalid index path")?;
    let query = Query {
        phrase: query.case_fold().collect(),
        exclude,
        start: date_from.map(|date| date_bound(date, false)).transpose()?,
        end: date_to.map(|date| date_bound(date, true)).transpose()?,
        limit,
        offset,
    };
    query
        .run(repo, &path, directories)
        .map_err(|e| format!("Session search index failed: {e}"))
}

pub fn _search_excerpt(content: &str, position: usize) -> String {
    let mut folded = 0;
    let mut original = 0;
    for (index, c) in content.chars().enumerate() {
        folded += std::iter::once(c).case_fold().count();
        if folded > position {
            original = index;
            break;
        }
    }
    let start = original.saturating_sub(150);
    let mut remaining = content.chars().skip(start);
    let mut snippet = remaining.by_ref().take(600).collect::<String>();
    if start != 0 {
        snippet.insert(0, '…');
    }
    if remaining.next().is_some() {
        snippet.push('…');
    }
    snippet
}
