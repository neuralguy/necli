use super::_filters::should_ignore;
use crate::{
    application::workspace_context::{expand_user, resolve_non_strict},
    core::ports::diagnostics::DiagnosticSink,
};
use regex::Regex;
use std::{
    collections::HashSet,
    fs,
    io::{Read, Result as IoResult},
    path::{Path, PathBuf},
    sync::LazyLock,
};

const MAX_FILE_SIZE: usize = 100 * 1024;
const TOTAL_SIZE: usize = 300 * 1024;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileReference {
    pub raw: String,
    pub path_str: String,
    pub resolved_path: PathBuf,
    pub is_dir: bool,
    pub content: Option<String>,
    pub error: Option<String>,
}
fn reference(
    raw: &str,
    path: &str,
    resolved: PathBuf,
    is_dir: bool,
    error: Option<String>,
) -> FileReference {
    FileReference {
        raw: raw.into(),
        path_str: path.into(),
        resolved_path: resolved,
        is_dir,
        content: None,
        error,
    }
}

pub fn parse_at_references(text: &str, working_dir: &Path) -> Vec<FileReference> {
    static PATTERN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"@(?:"([^"\n]+)"|'([^'\n]+)'|([^\s"'<>]+))"#).unwrap());
    let base = resolve_non_strict(working_dir).unwrap_or_else(|_| working_dir.to_path_buf());
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for capture in PATTERN.captures_iter(text) {
        let raw = capture.get(0).unwrap();
        if raw.start() > 0
            && !text[..raw.start()]
                .chars()
                .next_back()
                .is_some_and(char::is_whitespace)
        {
            continue;
        }
        let path_str = (1..=3)
            .find_map(|i| capture.get(i).map(|m| m.as_str()))
            .unwrap();
        if matches!(path_str, "tool" | "plan" | "param") {
            continue;
        }
        // Only the explicit, complete keyword selects the whole workspace.
        // @"all" denotes a file and @all<... is not a standalone keyword.
        if raw.as_str() == "@all" {
            if text[raw.end()..].starts_with(|ch: char| !ch.is_whitespace()) {
                continue;
            }
            if seen.insert(base.clone()) {
                out.push(reference("@all", ".", base.clone(), true, None));
            }
            continue;
        }
        let joined = base.join(expand_user(path_str));
        let path = resolve_non_strict(&joined).unwrap_or(joined);
        if !path.starts_with(&base) {
            out.push(reference(
                raw.as_str(),
                path_str,
                path,
                false,
                Some(format!("outside working directory: {path_str}")),
            ));
            continue;
        }
        if !seen.insert(path.clone()) {
            continue;
        }
        if !path.exists() {
            let alt = working_dir.join(path_str.trim_end_matches('/'));
            let alt = resolve_non_strict(&alt).unwrap_or(alt);
            if alt.exists() && alt.starts_with(&base) {
                out.push(reference(
                    raw.as_str(),
                    path_str,
                    alt.clone(),
                    alt.is_dir(),
                    None,
                ));
            } else {
                out.push(reference(
                    raw.as_str(),
                    path_str,
                    path,
                    false,
                    Some(format!("not found: {path_str}")),
                ));
            }
        } else {
            out.push(reference(
                raw.as_str(),
                path_str,
                path.clone(),
                path.is_dir(),
                None,
            ));
        }
    }
    out
}

/// The same byte budget applies to direct files and recursive references.
/// Charge the larger of bytes consumed and normalized UTF-8 bytes emitted;
/// headings and truncation notices are not file contents.
#[derive(Default)]
struct FileBudget {
    used: usize,
    notified: bool,
}

struct FileChunk {
    content: String,
    truncated: bool,
}

impl FileBudget {
    fn exhausted(&mut self, lines: &mut Vec<String>) -> bool {
        if self.used < TOTAL_SIZE {
            return false;
        }
        if !self.notified {
            lines.push(format!(
                "… [context size limit reached, {} bytes] …",
                self.used
            ));
            self.notified = true;
        }
        true
    }

    fn read(&mut self, path: &Path, diagnostics: &dyn DiagnosticSink) -> Option<FileChunk> {
        self.read_bounded(path)
            .map_err(|_| {
                diagnostics.record(
                    "debug",
                    "ui.file_read_failed",
                    &format!("Referenced file read failed for {}", path.display()),
                    &Default::default(),
                );
            })
            .ok()
    }

    fn read_bounded(&mut self, path: &Path) -> IoResult<FileChunk> {
        let file = {
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                fs::OpenOptions::new()
                    .read(true)
                    .custom_flags(libc::O_NONBLOCK)
                    .open(path)?
            }
            #[cfg(not(unix))]
            {
                fs::File::open(path)?
            }
        };
        let metadata = file.metadata()?;
        if !metadata.is_file() {
            return Err(std::io::Error::other("Reference is not a regular file"));
        }
        let limit = MAX_FILE_SIZE.min(TOTAL_SIZE - self.used);
        let mut bytes = Vec::new();
        file.take((limit + 1) as u64).read_to_end(&mut bytes)?;
        let size = metadata.len().max(bytes.len() as u64);
        let mut truncated = size > limit as u64;
        bytes.truncate(limit);
        let charged = bytes.len();
        if truncated {
            // A valid multibyte character cut by the byte limit should not
            // turn into a replacement character in the model's context.
            if let Err(error) = std::str::from_utf8(&bytes) {
                if error.error_len().is_none() {
                    bytes.truncate(error.valid_up_to());
                }
            }
        }
        let mut content = String::from_utf8_lossy(&bytes)
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        if content.len() > limit {
            content.truncate(content.floor_char_boundary(limit));
            truncated = true;
        }
        self.used += charged.max(content.len());
        if truncated {
            content.push_str(&format!("\n... [truncated, {size} bytes total]"));
        }
        Ok(FileChunk { content, truncated })
    }
}
fn within(path: &Path, root: &Path) -> bool {
    resolve_non_strict(path).is_ok_and(|real| real.starts_with(root))
}

fn collect_dir_files(
    base: &Path,
    diagnostics: &dyn DiagnosticSink,
    max: usize,
) -> Vec<(PathBuf, PathBuf)> {
    fn walk(
        base: &Path,
        path: &Path,
        diagnostics: &dyn DiagnosticSink,
        max: usize,
        out: &mut Vec<(PathBuf, PathBuf)>,
    ) {
        if out.len() >= max {
            return;
        }
        let entries = match fs::read_dir(path) {
            Ok(entries) => entries,
            Err(_) => {
                diagnostics.record(
                    "debug",
                    "ui.directory_reference_scan_failed",
                    &format!("Directory reference scan failed for {}", path.display()),
                    &Default::default(),
                );
                return;
            }
        };
        let mut entries = entries.filter_map(Result::ok).collect::<Vec<_>>();
        entries.sort_by_key(|entry| entry.file_name());
        let mut directories = Vec::new();
        for entry in entries {
            let name = entry.file_name();
            let p = entry.path();
            if p.is_dir() {
                if entry.file_type().is_ok_and(|t| !t.is_symlink())
                    && !should_ignore(&name.to_string_lossy(), true)
                    && within(&p, base)
                {
                    directories.push(p);
                }
            } else if !should_ignore(&name.to_string_lossy(), false) && within(&p, base) {
                if let Ok(relative) = p.strip_prefix(base) {
                    out.push((relative.to_path_buf(), p));
                }
                if out.len() >= max {
                    return;
                }
            }
        }
        for path in directories {
            walk(base, &path, diagnostics, max, out);
            if out.len() >= max {
                break;
            }
        }
    }
    let mut out = Vec::new();
    walk(base, base, diagnostics, max, &mut out);
    out
}

fn dir_tree(base: &Path, diagnostics: &dyn DiagnosticSink, max_depth: usize) -> String {
    fn walk(
        base: &Path,
        path: &Path,
        prefix: &str,
        depth: usize,
        max_depth: usize,
        diagnostics: &dyn DiagnosticSink,
        lines: &mut Vec<String>,
    ) {
        if depth > max_depth {
            return;
        }
        let entries = match fs::read_dir(path) {
            Ok(entries) => entries,
            Err(_) => {
                diagnostics.record(
                    "debug",
                    "ui.directory_tree_scan_failed",
                    &format!("Directory tree scan failed for {}", path.display()),
                    &Default::default(),
                );
                return;
            }
        };
        let mut entries = entries
            .filter_map(Result::ok)
            .filter_map(|entry| {
                let p = entry.path();
                let folder = p.is_dir();
                let name = entry.file_name().to_string_lossy().into_owned();
                (!should_ignore(&name, folder) && within(&p, base)).then_some((p, folder, name))
            })
            .collect::<Vec<_>>();
        entries.sort_by_cached_key(|(_, folder, name)| (!*folder, name.to_lowercase()));
        let count = entries.len();
        for (index, (p, folder, name)) in entries.into_iter().enumerate() {
            let last = index + 1 == count;
            let connector = if last { "└── " } else { "├── " };
            lines.push(format!(
                "{prefix}{connector}{name}{}",
                if folder { "/" } else { "" }
            ));
            if folder {
                walk(
                    base,
                    &p,
                    &format!("{prefix}{}", if last { "    " } else { "│   " }),
                    depth + 1,
                    max_depth,
                    diagnostics,
                    lines,
                );
            }
        }
    }
    let mut out = Vec::new();
    walk(base, base, "", 0, max_depth, diagnostics, &mut out);
    out.join("\n")
}
fn file_heading(path: &str, truncated: bool) -> String {
    if truncated {
        format!("--- Partial contents of {path} (read only if more is needed) ---")
    } else {
        format!("--- Contents of {path} (no need to reread) ---")
    }
}

pub fn expand_at_references(
    text: &str,
    working_dir: &Path,
    diagnostics: &dyn DiagnosticSink,
) -> (String, String, Vec<FileReference>) {
    let mut refs = parse_at_references(text, working_dir);
    let mut parts = Vec::new();
    let mut budget = FileBudget::default();
    for rf in &mut refs {
        if rf.error.is_some() {
            continue;
        }
        if budget.exhausted(&mut parts) {
            rf.error = Some("context size limit reached".into());
            continue;
        }
        if rf.is_dir {
            let tree = dir_tree(&rf.resolved_path, diagnostics, 3);
            let files = collect_dir_files(&rf.resolved_path, diagnostics, 30);
            let mut lines = vec![
                format!("--- @{} (directory) ---", rf.path_str),
                format!("Tree:\n{tree}"),
                String::new(),
            ];
            for (relative, path) in files {
                if budget.exhausted(&mut lines) {
                    break;
                }
                if let Some(FileChunk { content, truncated }) = budget.read(&path, diagnostics) {
                    let path = if rf.path_str == "." {
                        relative
                    } else {
                        Path::new(&rf.path_str).join(relative)
                    };
                    let name = path.to_string_lossy().replace('\\', "/");
                    lines.push(file_heading(&name, truncated));
                    lines.push(content);
                    lines.push(String::new());
                }
            }
            lines.push(format!("--- end @{} ---", rf.path_str));
            let value = lines.join("\n");
            rf.content = Some(value.clone());
            parts.push(value);
        } else if let Some(FileChunk { content, truncated }) =
            budget.read(&rf.resolved_path, diagnostics)
        {
            let value = format!(
                "{}\n{content}\n--- end @{} ---",
                file_heading(&rf.path_str, truncated),
                rf.path_str
            );
            rf.content = Some(value.clone());
            parts.push(value);
        } else {
            rf.error = Some(format!("cannot read: {}", rf.path_str));
        }
    }
    (text.into(), parts.join("\n\n"), refs)
}
