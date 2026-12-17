//! Task-local changed-line reports owned by the subagent runtime, not the model.
use crate::application::{
    splitlines,
    workspace_context::{checked_path, resolve_non_strict},
};
use crate::core::models::tools::ToolCall;
use indexmap::IndexMap;
use std::collections::HashMap;
use std::path::{Path, PathBuf};

pub type ChangedRanges = IndexMap<String, Vec<String>>;

fn _read_lines(path: &Path) -> std::io::Result<Option<Vec<String>>> {
    let Ok(target) = checked_path(path) else {
        return Ok(None);
    };
    if !target.is_file() {
        return Ok(None);
    }
    let bytes = std::fs::read(target)?;
    let content = String::from_utf8_lossy(&bytes);
    Ok(Some(
        splitlines(&content)
            .into_iter()
            .map(str::to_owned)
            .collect(),
    ))
}

/// The longest contiguous match, with SequenceMatcher's earliest-i, then earliest-j
/// tie break. No junk/popular-line heuristic, even on files over 200 lines.
fn longest(
    before: &[String],
    positions: &HashMap<&str, Vec<usize>>,
    lo: usize,
    hi: usize,
    start: usize,
    end: usize,
) -> (usize, usize, usize) {
    let mut best = (lo, start, 0);
    let mut previous = HashMap::<usize, usize>::new();
    for (i, line) in before.iter().enumerate().take(hi).skip(lo) {
        let mut current = HashMap::new();
        if let Some(matches) = positions.get(line.as_str()) {
            for &j in &matches[matches.partition_point(|&j| j < start)..] {
                if j >= end {
                    break;
                }
                let length = previous.get(&j).copied().unwrap_or(0) + 1;
                current.insert(j + 1, length);
                if length > best.2 {
                    best = (i + 1 - length, j + 1 - length, length);
                }
            }
        }
        previous = current;
    }
    best
}

pub fn _ranges(before: Option<&[String]>, after: Option<&[String]>) -> Vec<String> {
    if before == after {
        return vec![];
    }
    let Some(after) = after else {
        return vec!["deleted".into()];
    };
    let Some(before) = before else {
        return vec![if after.is_empty() {
            "empty file".into()
        } else {
            format!("1-{}", after.len())
        }];
    };
    let mut positions = HashMap::<&str, Vec<usize>>::new();
    for (j, line) in after.iter().enumerate() {
        positions.entry(line).or_default().push(j);
    }
    let mut queue = vec![(0, before.len(), 0, after.len())];
    let mut blocks = vec![];
    while let Some((lo, hi, start, end)) = queue.pop() {
        let (i, j, len) = longest(before, &positions, lo, hi, start, end);
        if len == 0 {
            continue;
        }
        blocks.push((i, j, len));
        if lo < i && start < j {
            queue.push((lo, i, start, j));
        }
        if i + len < hi && j + len < end {
            queue.push((i + len, hi, j + len, end));
        }
    }
    blocks.sort_unstable();
    blocks.push((before.len(), after.len(), 0));
    let mut lines = vec![];
    let (mut prev_i, mut prev_j) = (0, 0);
    for (i, j, len) in blocks {
        if i != prev_i || j != prev_j {
            if j == prev_j {
                lines.push(format!("{} (deletion)", j.max(1)));
            } else {
                lines.push(format!("{}-{j}", prev_j + 1));
            }
        }
        prev_i = i + len;
        prev_j = j + len;
    }
    lines
}

pub struct TaskChanges {
    pub root: PathBuf,
    before: IndexMap<String, Option<Vec<String>>>,
}

impl TaskChanges {
    pub fn new(root: &Path) -> std::io::Result<Self> {
        Ok(Self {
            root: resolve_non_strict(root)?,
            before: IndexMap::new(),
        })
    }

    pub fn before_tool(&mut self, call: &ToolCall, writable: bool) -> std::io::Result<()> {
        if !writable {
            return Ok(());
        }
        let Some(raw) = call
            .args
            .get("path")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
        else {
            return Ok(());
        };
        let path = resolve_non_strict(&self.root.join(raw))?;
        let Ok(relative) = path.strip_prefix(&self.root) else {
            return Ok(());
        };
        let relative = relative
            .components()
            .map(|s| s.as_os_str().to_string_lossy())
            .collect::<Vec<_>>()
            .join("/");
        let relative = if relative.is_empty() {
            ".".into()
        } else {
            relative
        };
        if !self.before.contains_key(&relative) {
            self.before.insert(relative, _read_lines(&path)?);
        }
        Ok(())
    }

    pub fn report(&self) -> std::io::Result<ChangedRanges> {
        let mut result = ChangedRanges::new();
        for (relative, before) in &self.before {
            let after = _read_lines(&self.root.join(relative))?;
            let spans = _ranges(before.as_deref(), after.as_deref());
            if !spans.is_empty() {
                result.insert(relative.clone(), spans);
            }
        }
        result.sort_keys();
        Ok(result)
    }
}

pub fn changed_block(ranges: &ChangedRanges) -> String {
    let mut lines = vec!["CHANGED (runtime)".to_owned()];
    let mut sorted = ranges.iter().collect::<Vec<_>>();
    sorted.sort_by_key(|(name, _)| *name);
    for (path, spans) in sorted {
        lines.push(format!("{path} - {}", spans.join(", ")));
    }
    if lines.len() == 1 {
        lines.push("none".into());
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    fn lines(s: &str) -> Vec<String> {
        s.split_whitespace().map(str::to_owned).collect()
    }
    #[test]
    fn opcode_ranges_omit_equal_lines_and_respect_earliest_match() {
        assert_eq!(
            _ranges(Some(&lines("a a b c")), Some(&lines("a b c d"))),
            ["1 (deletion)", "4-4"]
        );
        assert_eq!(
            _ranges(Some(&lines("a b x y c")), Some(&lines("a v x y"))),
            ["2-2", "4 (deletion)"]
        );
        assert_eq!(_ranges(None, Some(&[])), ["empty file"]);
        assert_eq!(_ranges(Some(&[]), None), ["deleted"]);
    }
    #[test]
    fn first_snapshot_wins() {
        let root = tempfile::tempdir().unwrap();
        let mut changes = TaskChanges::new(root.path()).unwrap();
        let mut call = ToolCall::new("write");
        call.args.insert("path".into(), "data.txt".into());
        changes.before_tool(&call, true).unwrap();
        std::fs::write(root.path().join("data.txt"), "a\nb\n").unwrap();
        changes.before_tool(&call, true).unwrap();
        std::fs::write(root.path().join("data.txt"), "a\nb\nc\n").unwrap();
        assert_eq!(
            changed_block(&changes.report().unwrap()),
            "CHANGED (runtime)\ndata.txt - 1-3"
        );
    }
}
