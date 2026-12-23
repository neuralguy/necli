//! On-disk prompt history and validated editor placeholders.
use super::super::shell_contracts::MarkedText;
use crate::{
    core::{model_mapper::json_dumps, models::primitives::JsonMap},
    infrastructure::persistence::atomic::{atomic_write_text, lock_file},
    interfaces::shared::localization::Localization,
};
use chrono::{DateTime, Duration as ChronoDuration, Local, NaiveDateTime, TimeZone};
use indexmap::IndexMap;
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    fs::{self, OpenOptions},
    io::{self, Write},
    ops::Range,
    path::{Path, PathBuf},
    sync::Arc,
};

pub const MAX_HISTORY_DISPLAY_CHARS: usize = 5000;

#[derive(Default)]
struct Record {
    stamp: String,
    metadata: Option<String>,
    lines: Vec<String>,
}

fn read_history_records(text: &str) -> Vec<Record> {
    let mut records = Vec::new();
    let mut record = Record::default();
    for line in text.lines() {
        if let Some(stamp) = line.strip_prefix("# ") {
            if !record.stamp.is_empty() {
                records.push(std::mem::take(&mut record));
            }
            record.stamp = stamp.trim().to_owned();
        } else if !record.stamp.is_empty() {
            if line.starts_with("#ui ") {
                record.metadata = Some(line.to_owned());
            } else if let Some(line) = line.strip_prefix('+') {
                record.lines.push(line.to_owned());
            }
        }
    }
    if !record.stamp.is_empty() {
        records.push(record);
    }
    records
}

fn history_recent(stamp: &str, cutoff: DateTime<Local>, mut invalid: impl FnMut(&str)) -> bool {
    let stamp_iso = stamp.replacen(' ', "T", 1);
    if let Ok(aware) = DateTime::parse_from_rfc3339(&stamp_iso) {
        return aware >= cutoff;
    }
    if let Ok(naive) = NaiveDateTime::parse_from_str(&stamp_iso, "%Y-%m-%dT%H:%M:%S%.f") {
        return Local
            .from_local_datetime(&naive)
            .earliest()
            .is_none_or(|d| d >= cutoff);
    }
    invalid(stamp);
    true
}

// Pruning replaces the history file. A lock on that file would protect only
// the old inode, not an appender opening its replacement.
fn lock_history(path: &Path) -> io::Result<fs::File> {
    // lock_file also serves stores that create their own directories.
    // History must never create a missing profile as a side effect.
    if let Some(dir) = path.parent().filter(|dir| !dir.as_os_str().is_empty()) {
        fs::metadata(dir)?;
    }
    lock_file(path.with_added_extension("lock"))
}

pub fn prune_history_file(
    path: &Path,
    now: DateTime<Local>,
    mut failure_log: impl FnMut(&str),
) -> io::Result<bool> {
    if !path.try_exists()? {
        return Ok(false);
    }
    let mut warnings = Vec::new();
    let result = {
        let _lock = lock_history(path)?;
        prune_locked(path, now, &mut warnings)
    };
    // A diagnostic callback may access the same history again.
    for warning in warnings {
        failure_log(&warning);
    }
    result
}

fn prune_locked(path: &Path, now: DateTime<Local>, warnings: &mut Vec<String>) -> io::Result<bool> {
    let original = match fs::read_to_string(path) {
        Ok(text) => text,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(e),
    };
    let records = read_history_records(&original);
    let count = records.len();
    let kept = records
        .into_iter()
        .filter(|r| {
            history_recent(&r.stamp, now - ChronoDuration::days(7), |stamp| {
                warnings.push(format!("Invalid history timestamp {stamp:?}"));
            })
        })
        .collect::<Vec<_>>();
    if kept.len() == count {
        return Ok(false);
    }
    let mut text = String::new();
    for r in kept {
        text.push_str(&format!("\n# {}\n", r.stamp));
        if let Some(meta) = r.metadata {
            text.push_str(&meta);
            text.push('\n');
        }
        for line in r.lines {
            text.push('+');
            text.push_str(&line);
            text.push('\n');
        }
    }
    atomic_write_text(path, &text)?;
    Ok(true)
}

type Blocks = IndexMap<String, Arc<str>>;

#[derive(Deserialize)]
struct Metadata {
    display: String,
    #[serde(default)]
    blocks: IndexMap<String, [usize; 2]>,
}

/// Return non-overlapping labels in the original text only. In particular,
/// do not interpret a second label inside the body of a pasted document.
fn labels<'a>(
    text: &'a str,
    blocks: &'a Blocks,
) -> impl Iterator<Item = (Range<usize>, &'a Arc<str>)> {
    let mut start = None;
    text.match_indices(['[', ']'])
        .filter_map(move |(offset, bracket)| {
            if bracket == "[" {
                start = Some(offset);
                return None;
            }
            let range = start.take()?..offset + 1;
            let body = blocks.get(&text[range.clone()])?;
            Some((range, body))
        })
}

/// Saved offsets are Unicode character positions, not UTF-8 bytes. Bind
/// metadata only if its expansion reproduces this exact record byte-for-byte.
fn decode_entry(full: &str, metadata: &str) -> Option<(MarkedText, Blocks)> {
    let Metadata { display, blocks } = serde_json::from_str(metadata.strip_prefix("#ui ")?).ok()?;
    if blocks.is_empty() {
        return (display == full).then(|| (MarkedText::plain(display), Blocks::new()));
    }
    let offsets: Vec<_> = full
        .char_indices()
        .map(|(i, _)| i)
        .chain([full.len()])
        .collect();
    let mut values = Blocks::new();
    for (marker, [start, end]) in blocks {
        if start >= end || marker.is_empty() || !display.contains(&marker) {
            return None;
        }
        let body = full.get(*offsets.get(start)?..*offsets.get(end)?)?;
        values.insert(marker, Arc::from(body));
    }
    let mut ranges = Vec::new();
    let mut matched = HashSet::new();
    let mut rest = full;
    let mut start = 0;
    for (range, body) in labels(&display, &values) {
        matched.insert(&display[range.clone()]);
        rest = rest
            .strip_prefix(&display[start..range.start])?
            .strip_prefix(body.as_ref())?;
        start = range.end;
        ranges.push((range, body.clone()));
    }
    if rest != &display[start..] || matched.len() != values.len() {
        return None;
    }
    let mut entry = MarkedText::plain(display);
    for (range, body) in ranges {
        entry.bind_history(range, body);
    }
    Some((entry, values))
}

pub struct CollapsibleFileHistory {
    pub(super) path: PathBuf,
    blocks: Blocks,
}

impl CollapsibleFileHistory {
    pub fn new(path: impl Into<PathBuf>) -> Self {
        Self {
            path: path.into(),
            blocks: Blocks::new(),
        }
    }

    pub fn load_history_strings(
        &mut self,
        localization: &Localization<'_>,
        warn: impl FnMut(&str),
    ) -> io::Result<Vec<String>> {
        Ok(self
            .load_entries(localization, warn)?
            .into_iter()
            .map(|entry| entry.text)
            .collect())
    }

    pub(super) fn load_entries(
        &mut self,
        localization: &Localization<'_>,
        mut warn: impl FnMut(&str),
    ) -> io::Result<Vec<MarkedText>> {
        self.blocks.clear();
        let data = match fs::read_to_string(&self.path) {
            Ok(data) => data,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(vec![]),
            Err(e) => return Err(e),
        };
        let mut history = Vec::new();
        for r in read_history_records(&data) {
            if r.lines.is_empty() {
                continue;
            }
            let full = r.lines.join("\n");
            if let Some(metadata) = r.metadata {
                if let Some((entry, blocks)) = decode_entry(&full, &metadata) {
                    self.blocks.extend(blocks);
                    history.push(entry);
                    continue;
                }
                warn("Invalid prompt history display metadata; using original text");
            }
            let count = full.chars().count();
            if count > MAX_HISTORY_DISPLAY_CHARS {
                let args = JsonMap::from_iter([("n".into(), json!(count))]);
                let marker = localization
                    .t("prompt.pasted_chars", &args)
                    .unwrap_or_else(|_| format!("[Pasted {count} characters]"));
                let digest = format!("{:x}", Sha256::digest(full.as_bytes()));
                let compact = format!("{} #{}]", marker.trim_end_matches(']'), &digest[..16]);
                let body: Arc<str> = full.into();
                self.blocks.insert(compact.clone(), body.clone());
                let mut entry = MarkedText::plain(compact);
                entry.bind_history(0..entry.text.len(), body);
                history.push(entry);
            } else {
                history.push(MarkedText::plain(full));
            }
        }
        history.reverse();
        Ok(history)
    }

    /// Compare the real last submission, never the display of another row
    /// resolved against a global dictionary with possibly reused labels.
    pub(super) fn ends_with_entry(&self, text: &str) -> bool {
        fs::read_to_string(&self.path).is_ok_and(|data| {
            read_history_records(&data)
                .into_iter()
                .rev()
                .find(|row| !row.lines.is_empty())
                .is_some_and(|row| row.lines.iter().map(String::as_str).eq(text.split('\n')))
        })
    }

    pub fn store_entry(
        &mut self,
        string: &str,
        display: &str,
        blocks: IndexMap<String, String>,
    ) -> io::Result<()> {
        let mut spans = JsonMap::new();
        for (marker, block) in &blocks {
            if display.contains(marker) && !block.is_empty() {
                if let Some(byte) = string.find(block) {
                    let start = string[..byte].chars().count();
                    spans.insert(
                        marker.clone(),
                        json!([start, start + block.chars().count()]),
                    );
                }
            }
        }
        let stamp = Local::now().naive_local();
        let mut record = format!("\n# {}\n", stamp.format("%Y-%m-%d %H:%M:%S%.6f"));
        if display != string {
            record.push_str("#ui ");
            record.push_str(&json_dumps(
                &json!({"display":display,"blocks":spans}),
                false,
            ));
            record.push('\n');
        }
        for line in string.split('\n') {
            record.push('+');
            record.push_str(line);
            record.push('\n');
        }
        {
            let _lock = lock_history(&self.path)?;
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(&self.path)?
                .write_all(record.as_bytes())?;
        }
        self.blocks.extend(
            blocks
                .into_iter()
                .map(|(name, body)| (name, Arc::<str>::from(body))),
        );
        Ok(())
    }

    pub fn resolve(&self, string: &str) -> String {
        let mut expanded = String::new();
        let mut start = 0;
        for (range, block) in labels(string, &self.blocks) {
            expanded.push_str(&string[start..range.start]);
            expanded.push_str(block);
            start = range.end;
        }
        expanded.push_str(&string[start..]);
        expanded
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pruning_keeps_concurrent_submissions_and_releases_lock_before_diagnostics() {
        use std::{sync::mpsc, thread, time::Duration};

        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("history.txt");
        fs::write(
            &path,
            "# 2000-01-01T00:00:00Z\n+expired\n# invalid\n+keep\n",
        )
        .unwrap();
        let append = |text| {
            CollapsibleFileHistory::new(&path)
                .store_entry(text, text, IndexMap::new())
                .unwrap();
        };
        append("first");
        // The invalid timestamp gives us a deterministic interleaving point.
        // Previously a second client could finish before the stale rewrite.
        thread::scope(|scope| {
            let changed = prune_history_file(&path, Local::now(), |warning| {
                assert!(warning.contains("Invalid history timestamp"));
                let (tx, rx) = mpsc::sync_channel(1);
                scope.spawn(move || {
                    append("second");
                    let _ = tx.send(());
                });
                rx.recv_timeout(Duration::from_secs(5)).unwrap();
            })
            .unwrap();
            assert!(changed);
        });
        let after = fs::read_to_string(&path).unwrap();
        let lines: Vec<_> = after.lines().filter(|line| line.starts_with('+')).collect();
        assert_eq!(lines, ["+keep", "+first", "+second"]);
        assert!(!prune_history_file(&path, Local::now(), |_| {}).unwrap());
    }

    #[test]
    fn missing_history_does_not_create_parents_or_locks() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("missing/history");
        assert!(!prune_history_file(&path, Local::now(), |_| {}).unwrap());
        let error = CollapsibleFileHistory::new(&path)
            .store_entry("text", "text", IndexMap::new())
            .unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::NotFound);
        assert_eq!(fs::read_dir(dir.path()).unwrap().count(), 0);
    }

    #[test]
    fn failed_lock_prevents_pruning_and_unlocked_append() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("history.txt");
        let original = "# 2000-01-01T00:00:00Z\n+expired\n";
        fs::write(&path, original).unwrap();
        fs::create_dir(dir.path().join("history.txt.lock")).unwrap();
        assert!(prune_history_file(&path, Local::now(), |_| {}).is_err());
        assert!(CollapsibleFileHistory::new(&path)
            .store_entry("text", "text", IndexMap::new())
            .is_err());
        assert_eq!(fs::read_to_string(path).unwrap(), original);
    }

    #[test]
    fn history_display_requires_an_exact_round_trip() {
        let valid = r#"#ui {"display":"я [x]","blocks":{"[x]":[2,4]}}"#;
        assert!(decode_entry("я 世界", valid).is_some());
        for invalid in [
            r#"#ui {"display":"я [x]","blocks":{"[x]":[2,5]}}"#,
            r#"#ui {"display":"я [x]","blocks":{"[x]":[2,2]}}"#,
            r#"#ui {"display":"я [x]","blocks":{"[x]":[2,3]}}"#,
            r#"#ui {"display":"я [x]","blocks":{"":[2,4]}}"#,
            r#"#ui {"display":"я [x]","blocks":{"[x]":[2,4],"я":[0,1]}}"#,
            r#"#ui {"display":"я [x]","blocks":{}}"#,
        ] {
            assert!(decode_entry("я 世界", invalid).is_none());
        }
    }

    #[test]
    fn resolving_history_is_nonrecursive() {
        let mut history = CollapsibleFileHistory::new("unused");
        history
            .blocks
            .insert("[first]".into(), Arc::from("[second]"));
        history.blocks.insert("[second]".into(), Arc::from("body"));
        assert_eq!(history.resolve("[first] [second]"), "[second] body");
    }
}
