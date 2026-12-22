use super::{db, journal_events};
use crate::core::model_mapper::truthy;
use rusqlite::{Connection, TransactionBehavior};
use serde::{de::IgnoredAny, Deserialize};
use serde_json::Value;
use std::{fs, io, path::Path};

#[derive(Clone, Copy)]
pub(crate) enum Removal {
    Unused,
    Expired,
    Cleared { created_at: f64, position: i64 },
}

#[derive(Deserialize)]
struct Message {
    #[serde(rename = "role")]
    _role: String,
}
#[derive(Deserialize)]
struct History {
    messages: Vec<Message>,
    created_at: Option<f64>,
    #[serde(default)]
    journal_position: i64,
    #[serde(default)]
    compressed_stats: Value,
    #[serde(default)]
    task_runs: Vec<IgnoredAny>,
    #[serde(default)]
    subagent_runs: Vec<IgnoredAny>,
    #[serde(default)]
    subagent_activity: Vec<IgnoredAny>,
}

impl Removal {
    pub(crate) fn permitted(self, dir: &Path) -> bool {
        self.apply(dir, false).unwrap_or(false)
    }
    pub(crate) fn remove(self, dir: &Path) -> io::Result<bool> {
        self.apply(dir, true)
    }
    fn apply(self, dir: &Path, remove: bool) -> io::Result<bool> {
        let (root, id) = db::split(dir)?;
        let mut conn = db::open(root).map_err(io::Error::other)?;
        let tx = conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(io::Error::other)?;
        if !self.check(&tx, dir, id)? {
            return Ok(false);
        }
        if remove {
            db::remove(&tx, id).map_err(io::Error::other)?;
            fs::remove_dir_all(dir)?;
            tx.commit().map_err(io::Error::other)?;
        }
        Ok(true)
    }
    fn check(self, db: &Connection, dir: &Path, id: &str) -> io::Result<bool> {
        let protected: bool = db
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM pins WHERE session=?1)
             OR EXISTS(SELECT 1 FROM documents WHERE session=?1 AND (kind='plan' OR ?2))
             OR (?3 AND EXISTS(SELECT 1 FROM refs WHERE session=?1))",
                rusqlite::params![
                    id,
                    matches!(self, Self::Unused),
                    !matches!(self, Self::Expired)
                ],
                |r| r.get(0),
            )
            .map_err(io::Error::other)?;
        if protected {
            return Ok(false);
        }
        let stored = db::revision(db, id).map_err(io::Error::other)?.is_some();
        for entry in fs::read_dir(dir)? {
            let entry = entry?;
            let ty = entry.file_type()?;
            match entry.file_name().to_str() {
                Some("attachments" | "payloads") if ty.is_dir() => {
                    if !matches!(self, Self::Expired)
                        && fs::read_dir(entry.path())?.next().is_some()
                    {
                        return Ok(false);
                    }
                }
                Some("journal.lock") if ty.is_file() => (),
                Some("history.json" | "summary.json" | "session_notes.md" | "journal.jsonl")
                    if stored && ty.is_file() =>
                {
                    ()
                }
                _ => return Ok(false),
            }
        }
        if !stored {
            return Ok(!matches!(self, Self::Expired));
        }
        if matches!(self, Self::Expired)
            && !db
                .query_row(
                    "SELECT updated < unixepoch()-14*86400 FROM sessions WHERE id=?",
                    [id],
                    |r| r.get::<_, bool>(0),
                )
                .map_err(io::Error::other)?
        {
            return Ok(false);
        }
        let events = journal_events(db, id, true, true)?;
        if matches!(self, Self::Unused) && !events.is_empty() {
            return Ok(false);
        }
        let history: History = serde_json::from_slice(&db::history(db, id)?)?;
        if history.journal_position < 0
            || events
                .iter()
                .any(|e| e["kind"] != "checkpoint" || e["position"] != history.journal_position)
        {
            return Ok(false);
        }
        let has_work = !history.task_runs.is_empty()
            || !history.subagent_runs.is_empty()
            || !history.subagent_activity.is_empty()
            || truthy(&history.compressed_stats);
        Ok(match self {
            Self::Unused => !has_work && history.messages.is_empty(),
            Self::Cleared {
                created_at,
                position,
            } => {
                !has_work
                    && history.created_at == Some(created_at)
                    && history.journal_position == position
            }
            Self::Expired => super::ensure_no_database(dir).is_ok(),
        })
    }
}
