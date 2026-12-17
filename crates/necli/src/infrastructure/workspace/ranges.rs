//! Git-backed changed-line extraction for isolated worker workspaces.
use crate::{
    core::models::workspace::WorkspaceLease,
    infrastructure::tools::shell_process::{capture, decode_text},
};
use indexmap::IndexMap;
use regex::Regex;
use std::{process::Command, sync::LazyLock, time::Duration};

static HUNK: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@").unwrap());

/// Read an unstaged task-local diff relative to its own execution base.
pub fn git_changed_ranges(lease: &WorkspaceLease) -> IndexMap<String, Vec<String>> {
    let mut changes = IndexMap::<String, Vec<String>>::new();
    if lease.base_sha.is_empty() {
        return changes;
    }
    let mut command = Command::new("git");
    command
        .args([
            "-c",
            "core.quotepath=false",
            "diff",
            "--no-ext-diff",
            "--no-color",
            "-U0",
            &lease.base_sha,
            "--",
        ])
        .current_dir(&lease.path);
    let Ok(result) = capture(&mut command, None, Duration::from_secs(20)) else {
        return changes;
    };
    if !result.status.success() {
        return changes;
    }
    let mut current: Option<String> = None;
    for line in decode_text(&result.stdout).lines() {
        if line.starts_with("diff --git ") {
            current = shlex::split(line)
                .and_then(|fields| fields.get(3)?.strip_prefix("b/").map(str::to_owned));
            if let Some(path) = &current {
                changes.entry(path.clone()).or_default();
            }
        } else if let Some(path) = current.as_ref() {
            if line == "+++ /dev/null" {
                changes.insert(path.clone(), vec!["deleted".into()]);
            } else if let Some(new) = line.strip_prefix("+++ b/") {
                current = Some(new.to_owned());
                changes.entry(new.into()).or_default();
            } else if let Some(m) = HUNK.captures(line) {
                let Ok(start) = m[1].parse::<u64>() else {
                    continue;
                };
                let count = m
                    .get(2)
                    .and_then(|n| n.as_str().parse::<u64>().ok())
                    .unwrap_or(1);
                changes.get_mut(path).unwrap().push(if count == 0 {
                    format!("{} (deletion)", start.max(1))
                } else {
                    format!("{start}-{}", start.saturating_add(count - 1))
                });
            }
        }
    }
    changes.retain(|_, spans| !spans.is_empty());
    changes
}
