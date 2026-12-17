use crate::application::prompts::runtime_events::format_runtime_event;
use indexmap::IndexMap;
use std::collections::HashSet;

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ExternalChange {
    pub op: String,
    pub path: String,
    pub size: i64,
}

pub type FileStates = IndexMap<String, Option<(f64, i64)>>;

pub fn diff_file_states(
    old: &FileStates,
    new: &FileStates,
    own_paths: Option<&HashSet<String>>,
) -> Vec<ExternalChange> {
    let own: HashSet<_> = own_paths
        .into_iter()
        .flatten()
        .map(|p| p.strip_prefix("./").unwrap_or(p).trim_start_matches('/'))
        .collect();
    let mut changes = vec![];
    for (path, previous) in old {
        if own.contains(path.as_str()) {
            continue;
        }
        let current = new.get(path).copied().flatten();
        let (op, size) = match (*previous, current) {
            (None, Some((_, size))) => ("created", size),
            (Some((_, size)), None) => ("deleted", size),
            (Some(a), Some(b)) if a != b => ("modified", b.1),
            _ => continue,
        };
        changes.push(ExternalChange {
            op: op.into(),
            path: path.clone(),
            size,
        });
    }
    changes
}

pub fn format_changes_block(changes: &[ExternalChange]) -> String {
    if changes.is_empty() {
        return String::new();
    }
    let mut sorted: Vec<_> = changes.iter().collect();
    fn fields(op: &str) -> (u8, &'static str) {
        match op {
            "deleted" => (0, "✗"),
            "modified" => (1, "✎"),
            "created" => (2, "✚"),
            _ => panic!("unknown change operation: {op}"),
        }
    }
    sorted.sort_by(|a, b| {
        fields(&a.op)
            .0
            .cmp(&fields(&b.op).0)
            .then_with(|| a.path.cmp(&b.path))
    });
    let mut lines = vec![];
    let mut omitted_count = 0;
    for change in sorted {
        // Original checks len(lines) - 1 >= 50, admitting exactly 51 lines.
        if lines.len() >= 51 {
            omitted_count += 1;
            continue;
        }
        let mut line = format!("{} {:<8} {}", fields(&change.op).1, change.op, change.path);
        if change.op != "deleted" {
            line.push_str(&format!("  ({}b)", change.size));
        }
        lines.push(line);
    }
    if omitted_count > 0 {
        lines.push(format!("... and {omitted_count} more"));
    }
    format_runtime_event("external_file_changes", &lines.join("\n")).unwrap()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_tracked_changes_and_exclude_own_paths() {
        let old = FileStates::from([
            ("a".into(), None),
            ("b".into(), Some((1., 5))),
            ("c".into(), None),
        ]);
        let new = FileStates::from([
            ("a".into(), Some((1., 2))),
            ("new".into(), Some((2., 1))),
            ("c".into(), Some((1., 8))),
        ]);
        let changes = diff_file_states(&old, &new, Some(&HashSet::from([".//c".into()])));
        assert_eq!(format_changes_block(&changes), "[NECLI EVENT: external_file_changes]\n✗ deleted  b\n✚ created  a  (2b)\n[END NECLI EVENT]");
        assert!(format_changes_block(&vec![changes[0].clone(); 52]).contains("... and 1 more"));
    }
}
