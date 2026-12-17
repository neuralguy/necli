use super::{_filters::should_ignore, formatting::format_size};
use crate::{
    application::workspace_context::expand_user, interfaces::shared::localization::Localization,
};
use std::{
    collections::BinaryHeap,
    fs,
    path::{Path, PathBuf},
};
use unicode_casefold::UnicodeCaseFold;
const MAX_RESULTS: usize = 50;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Completion {
    pub text: String,
    /// Negative Unicode character offset relative to the editor cursor.
    pub start_position: isize,
    pub display: String,
    pub display_meta: String,
}

fn tr(localization: &Localization<'_>, key: &str) -> String {
    localization
        .t(key, &Default::default())
        .unwrap_or_else(|_| key.into())
}
pub fn find_at_reference(text: &str, cursor_position: usize) -> Option<&str> {
    if cursor_position == 0 || cursor_position > text.chars().count() {
        return None;
    }
    let cursor = text
        .char_indices()
        .nth(cursor_position)
        .map_or(text.len(), |(i, _)| i);
    let text = &text[..cursor];
    for (index, ch) in text.char_indices().rev() {
        if ch != '@'
            || index > 0
                && !text[..index]
                    .chars()
                    .next_back()
                    .is_some_and(char::is_whitespace)
        {
            continue;
        }
        let fragment = &text[index + 1..];
        return if let Some(ch) = fragment.chars().next().filter(|c| matches!(c, '\'' | '"')) {
            let path = &fragment[1..];
            if path.strip_suffix(ch).unwrap_or(path).contains(ch) {
                None
            } else {
                Some(fragment)
            }
        } else if fragment.chars().any(char::is_whitespace) {
            None
        } else {
            Some(fragment)
        };
    }
    None
}
// A size of None denotes a directory. Only retain the first few rows in
// display order, even while filtering a directory with many thousands of files.
fn candidates(
    root: &Path,
    base: &Path,
    prefix: &str,
    filter_part: &str,
) -> Vec<(String, Option<u64>)> {
    let Ok(base) = base.canonicalize() else {
        return Vec::new();
    };
    if !base.starts_with(root) {
        return Vec::new();
    }
    let Ok(listing) = fs::read_dir(base) else {
        return Vec::new();
    };
    let needle = filter_part.case_fold().collect::<String>();
    let mut results = BinaryHeap::new();
    for entry in listing.flatten() {
        let Ok(name) = entry.file_name().into_string() else {
            continue;
        };
        if name.starts_with('.')
            || name.chars().any(char::is_control)
            || (!needle.is_empty() && !name.case_fold().collect::<String>().contains(&needle))
        {
            continue;
        }
        let Ok(mut metadata) = entry.metadata() else {
            continue;
        };
        if metadata.is_symlink() {
            let Ok(path) = entry.path().canonicalize() else {
                continue;
            };
            if !path.starts_with(root) {
                continue;
            }
            let Ok(target) = path.metadata() else {
                continue;
            };
            metadata = target;
        }
        if (!metadata.is_dir() && !metadata.is_file()) || should_ignore(&name, metadata.is_dir()) {
            continue;
        }
        let size = metadata.is_file().then_some(metadata.len());
        results.push((size.is_some(), name.to_lowercase(), name, size));
        if results.len() > MAX_RESULTS * 3 {
            results.pop();
        }
    }
    results
        .into_sorted_vec()
        .into_iter()
        .map(|(_, _, name, size)| {
            (
                format!("{prefix}{name}{}", if size.is_none() { "/" } else { "" }),
                size,
            )
        })
        .collect()
}

pub fn scan_dir(base: &Path, prefix: &str, filter_part: &str) -> Vec<(String, bool)> {
    let Ok(root) = base.canonicalize() else {
        return Vec::new();
    };
    candidates(&root, base, prefix, filter_part)
        .into_iter()
        .map(|(path, size)| (path, size.is_none()))
        .collect()
}

/// Render a token the reference parser will read as this file, not a
/// keyword or the prefix of a filename. Its grammar has no quote escapes.
fn reference_token(path: &str, quote: Option<char>) -> Option<String> {
    let path = match path {
        "all" | "plan" | "param" | "tool" | "~" | "~/" => format!("./{path}"),
        _ => path.to_owned(),
    };
    match (path.contains('"'), path.contains('\'')) {
        (true, true) => None,
        (true, false) => Some(format!("'{path}'")),
        (false, true) => Some(format!("\"{path}\"")),
        _ => {
            let quote = quote.or_else(|| {
                (path.contains(['<', '>']) || path.chars().any(char::is_whitespace)).then_some('"')
            });
            Some(if let Some(q) = quote {
                format!("{q}{path}{q}")
            } else {
                path
            })
        }
    }
}

pub struct FileAtCompleter {
    pub working_dir: PathBuf,
}
impl FileAtCompleter {
    pub fn new(working_dir: PathBuf) -> Self {
        Self { working_dir }
    }
    pub fn set_working_dir(&mut self, path: PathBuf) {
        self.working_dir = path;
    }
    pub fn get_completions(
        &self,
        text: &str,
        cursor_position: usize,
        localization: &Localization<'_>,
    ) -> Vec<Completion> {
        let Some(reference) = find_at_reference(text, cursor_position) else {
            return vec![];
        };
        let quote = reference.chars().next().filter(|c| matches!(c, '\'' | '"'));
        let reference_length = reference.chars().count() as isize;
        let name = if let Some(quote) = quote {
            reference[1..]
                .strip_suffix(quote)
                .unwrap_or(&reference[1..])
        } else {
            reference
        };
        let mut out = Vec::new();
        if quote.is_none() && "all".starts_with(&name.to_lowercase()) {
            out.push(Completion {
                text: "all".into(),
                start_position: -(name.chars().count() as isize),
                display: "all".into(),
                display_meta: tr(localization, "ac.entire_project"),
            });
        }
        let normal = name.replace('\\', "/");
        let (base, prefix, filter) = if let Some((directory, filter)) = normal.rsplit_once('/') {
            let prefix = format!("{directory}/");
            (self.working_dir.join(expand_user(&prefix)), prefix, filter)
        } else {
            (self.working_dir.clone(), String::new(), name)
        };
        let Ok(root) = self.working_dir.canonicalize() else {
            return out;
        };
        for (rel, size) in candidates(&root, &base, &prefix, filter)
            .into_iter()
            .take(MAX_RESULTS)
        {
            let Some(text) = reference_token(&rel, quote) else {
                continue;
            };
            let meta = size.map_or_else(
                || tr(localization, "ac.folder"),
                |bytes| format_size(bytes.min(i64::MAX as u64) as i64),
            );
            out.push(Completion {
                text,
                start_position: -reference_length,
                display: rel,
                display_meta: meta,
            });
        }
        out
    }
}
pub fn slash_command_completions(
    commands: &[(String, String)],
    text_before_cursor: &str,
    localization: Option<&Localization<'_>>,
) -> Vec<Completion> {
    if !text_before_cursor.starts_with('/') || text_before_cursor.contains(' ') {
        return vec![];
    }
    let typed = text_before_cursor.to_lowercase();
    commands
        .iter()
        .filter(|(name, _)| name.starts_with(&typed))
        .map(|(name, description)| Completion {
            text: name.clone(),
            start_position: -(text_before_cursor.chars().count() as isize),
            display: name.clone(),
            display_meta: localization.map_or_else(|| description.clone(), |l| tr(l, description)),
        })
        .collect()
}
pub fn combined_completions(
    commands: &[(String, String)],
    path: &Path,
    text: &str,
    cursor: usize,
    localization: &Localization<'_>,
) -> Vec<Completion> {
    let end = text
        .char_indices()
        .nth(cursor)
        .map_or(text.len(), |(i, _)| i);
    let mut entries = slash_command_completions(commands, &text[..end], Some(localization));
    entries.extend(FileAtCompleter::new(path.to_owned()).get_completions(
        text,
        cursor,
        localization,
    ));
    entries
}
