//! Shared deletion rules. Absence of a user turn isn't proof a directory is
//! disposable: uploads and worker records can exist before the first turn.
use crate::core::model_mapper::truthy;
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

#[derive(Deserialize)]
struct Checkpoint {
    kind: String,
    position: i64,
}

impl Removal {
    pub(crate) fn permitted(self, directory: &Path) -> bool {
        self.check(directory).unwrap_or_else(|error| {
            log::warn!(
                "Preserving unreadable session {}: {error}",
                directory.display()
            );
            false
        })
    }

    fn check(self, directory: &Path) -> io::Result<bool> {
        if !fs::symlink_metadata(directory)?.is_dir() {
            return Ok(false);
        }
        let mut history_path = None;
        let mut checkpoint = None;
        let mut has_derived_files = false;
        for entry in fs::read_dir(directory)? {
            let entry = entry?;
            let ty = entry.file_type()?;
            if ty.is_dir() {
                if !matches!(entry.file_name().to_str(), Some("attachments" | "payloads")) {
                    return Ok(false);
                }
                if !matches!(self, Self::Expired) && fs::read_dir(entry.path())?.next().is_some() {
                    return Ok(false);
                }
                continue;
            }
            if !ty.is_file() {
                return Ok(false);
            }
            match entry.file_name().to_str() {
                Some("journal.lock") => {}
                Some("history.json") => history_path = Some(entry.path()),
                Some("summary.json" | "session_notes.md") => has_derived_files = true,
                Some("journal.jsonl") => {
                    let len = entry.metadata()?.len();
                    if len == 0 {
                        continue;
                    }
                    // Never treat a live, torn or unrecognized journal as
                    // disposable. A compacted marker alone contains no turn.
                    if matches!(self, Self::Unused) || len > 128 {
                        return Ok(false);
                    }
                    let data = fs::read(entry.path())?;
                    if !data.ends_with(b"\n") {
                        return Ok(false);
                    }
                    let marker: Checkpoint = serde_json::from_slice(&data)?;
                    if marker.kind != "checkpoint" {
                        return Ok(false);
                    }
                    checkpoint = Some(marker.position);
                }
                _ => return Ok(false),
            }
        }
        let Some(history_path) = history_path else {
            return Ok(!matches!(self, Self::Expired)
                && !has_derived_files
                && checkpoint.is_none());
        };
        let history: History = serde_json::from_slice(&fs::read(history_path)?)?;
        if history.journal_position < 0 || checkpoint.is_some_and(|p| p != history.journal_position)
        {
            return Ok(false);
        }
        let has_work = !history.task_runs.is_empty()
            || !history.subagent_runs.is_empty()
            || !history.subagent_activity.is_empty()
            || truthy(&history.compressed_stats);
        Ok(match self {
            Self::Unused => !has_work && history.messages.is_empty() && !has_derived_files,
            Self::Cleared {
                created_at,
                position,
            } => {
                !has_work
                    && history.created_at == Some(created_at)
                    && history.journal_position == position
            }
            Self::Expired => super::ensure_no_database(directory).is_ok(),
        })
    }
}
