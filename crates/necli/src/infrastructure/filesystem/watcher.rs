use super::super::persistence::settings_store::resolve_non_strict;
use std::{
    collections::{HashMap, HashSet},
    fs, io,
    path::Path,
    time::UNIX_EPOCH,
};

pub type FileStates = HashMap<String, Option<(f64, u64)>>;

pub fn capture_file_states(working_dir: &str, paths: &HashSet<String>) -> io::Result<FileStates> {
    let root = resolve_non_strict(Path::new(working_dir))?;
    let mut states = FileStates::new();
    for path in paths {
        let file_path = root.join(path);
        let Ok(resolved) = resolve_non_strict(&file_path) else {
            continue;
        };
        let Ok(relative) = resolved.strip_prefix(&root) else {
            continue;
        };
        let normalized_path = relative.to_string_lossy().into_owned();
        let metadata = match fs::metadata(&file_path) {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                states.insert(normalized_path, None);
                continue;
            }
            Err(_) => continue,
        };
        if metadata.is_file() {
            if let Ok(when) = metadata.modified() {
                let timestamp = when
                    .duration_since(UNIX_EPOCH)
                    .map(|d| d.as_secs_f64())
                    .unwrap_or_else(|e| -e.duration().as_secs_f64());
                states.insert(normalized_path, Some((timestamp, metadata.len())));
            }
        }
    }
    Ok(states)
}

pub struct WorkspaceFileStateReader;
impl WorkspaceFileStateReader {
    pub fn capture(&self, working_dir: &str, paths: &HashSet<String>) -> io::Result<FileStates> {
        capture_file_states(working_dir, paths)
    }
}

impl crate::core::ports::workspace::FileStateReader for WorkspaceFileStateReader {
    fn capture(
        &self,
        working_dir: &str,
        paths: &HashSet<String>,
    ) -> indexmap::IndexMap<String, Option<(f64, i64)>> {
        capture_file_states(working_dir, paths)
            .unwrap_or_default()
            .into_iter()
            .map(|(p, s)| (p, s.map(|(t, n)| (t, n as i64))))
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn captures_missing_but_not_directories_or_outside_files() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        fs::write(d.path().join("a"), b"abc")?;
        let mut paths: HashSet<_> = ["a", "missing", "../outside", "."]
            .into_iter()
            .map(str::to_owned)
            .collect();
        paths.insert(d.path().join("a").to_string_lossy().into_owned());
        let states = capture_file_states(d.path().to_str().unwrap(), &paths)?;
        assert_eq!(states.len(), 2);
        assert_eq!(states["a"].unwrap().1, 3);
        assert_eq!(states["missing"], None);
        Ok(())
    }
}
