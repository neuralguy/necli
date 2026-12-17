use regex::{Captures, Regex};
use std::collections::HashSet;
use std::env;
use std::fmt;
use std::fs;
use std::future::Future;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::sync::LazyLock;
use unicode_casefold::UnicodeCaseFold;

// As with ContextVar tokens, nested scopes restore the previous value on all exits.
use super::{scoped, scoped_future};
use std::cell::RefCell;
thread_local! {
    static WORKING_DIR: RefCell<PathBuf> = RefCell::new(ORIGINAL_DIR.clone());
    static SANDBOX_ROOTS: RefCell<Option<Vec<PathBuf>>> = const { RefCell::new(None) };
}

static ORIGINAL_DIR: LazyLock<PathBuf> =
    LazyLock::new(|| env::current_dir().expect("unable to read current directory"));

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SandboxDenied(pub String);

impl fmt::Display for SandboxDenied {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for SandboxDenied {}
impl From<SandboxDenied> for String {
    fn from(e: SandboxDenied) -> Self {
        e.0
    }
}

pub fn use_sandbox<T>(roots: Option<Vec<PathBuf>>, operation: impl FnOnce() -> T) -> T {
    scoped(&SANDBOX_ROOTS, roots, operation)
}
pub async fn use_sandbox_async<F: Future>(roots: Option<Vec<PathBuf>>, operation: F) -> F::Output {
    scoped_future(&SANDBOX_ROOTS, roots, operation).await
}

pub fn sandbox_roots() -> Option<Vec<PathBuf>> {
    SANDBOX_ROOTS.with_borrow(Clone::clone)
}

fn lexical_normalize(path: &Path) -> PathBuf {
    let mut resolved = PathBuf::new();
    for component in path.components() {
        match component {
            Component::CurDir => (),
            Component::ParentDir if resolved.file_name().is_some_and(|s| s != "..") => {
                resolved.pop();
            }
            Component::ParentDir if resolved.has_root() => (),
            _ => resolved.push(component),
        }
    }
    if resolved.as_os_str().is_empty() {
        resolved.push(".");
    }
    resolved
}

/// Resolve every existing symlink, including a dangling final link. Unlike canonicalize,
/// a missing tail is allowed, but must not hide an escape through a symlink or '..'.
pub(crate) fn resolve_non_strict(path: &Path) -> io::Result<PathBuf> {
    fn resolve_from(
        mut current: PathBuf,
        path: &Path,
        seen: &mut HashSet<PathBuf>,
    ) -> io::Result<PathBuf> {
        for component in path.components() {
            match component {
                Component::CurDir => continue,
                Component::ParentDir => {
                    current.pop();
                    continue;
                }
                Component::RootDir | Component::Prefix(_) => {
                    current.push(component);
                    continue;
                }
                Component::Normal(_) => (),
            }
            current.push(component);
            match fs::symlink_metadata(&current) {
                Ok(metadata) if metadata.file_type().is_symlink() => {
                    let link = current.clone();
                    if !seen.insert(link.clone()) || seen.len() > 256 {
                        return Err(io::Error::other(format!(
                            "Symlink loop from '{}'",
                            link.display()
                        )));
                    }
                    let target = fs::read_link(&current)?;
                    current.pop();
                    current = resolve_from(current, &target, seen)?;
                    seen.remove(&link);
                }
                Ok(_) => (),
                Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                Err(e) => return Err(e),
            }
        }
        Ok(current)
    }
    let base = if path.is_absolute() {
        PathBuf::new()
    } else {
        env::current_dir()?
    };
    resolve_from(base, path, &mut HashSet::new())
}

pub fn checked_path(path: &Path) -> Result<PathBuf, SandboxDenied> {
    let Some(roots) = sandbox_roots() else {
        return Ok(path.to_owned());
    };
    let cannot_resolve = |e| {
        SandboxDenied(format!(
            "[sandbox] Cannot resolve path: {}: {e}",
            path.display()
        ))
    };
    let resolved = resolve_non_strict(path).map_err(cannot_resolve)?;
    if !roots.iter().any(|root| resolved.starts_with(root)) {
        return Err(SandboxDenied(format!(
            "[sandbox] Access outside allowed folders: {}",
            path.display()
        )));
    }
    match fs::metadata(&resolved) {
        Ok(m) if !m.is_dir() && !m.is_file() => Err(SandboxDenied(format!(
            "[sandbox] Not a regular file or directory: {}",
            path.display()
        ))),
        Ok(_) => Ok(resolved),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(resolved),
        Err(e) => Err(cannot_resolve(e)),
    }
}

pub fn use_working_dir<T>(path: impl Into<PathBuf>, operation: impl FnOnce() -> T) -> T {
    scoped(&WORKING_DIR, path.into(), operation)
}
pub async fn use_working_dir_async<F: Future>(path: impl Into<PathBuf>, operation: F) -> F::Output {
    scoped_future(&WORKING_DIR, path.into(), operation).await
}

pub fn get_working_dir() -> PathBuf {
    WORKING_DIR.with_borrow(Clone::clone)
}

pub(crate) fn expand_user(path: &str) -> PathBuf {
    if path == "~" || path.starts_with("~/") || (cfg!(windows) && path.starts_with("~\\")) {
        if let Some(home) = env::home_dir() {
            let suffix = path.get(2..).unwrap_or_default();
            return home.join(suffix.trim_start_matches(std::path::is_separator));
        }
    }
    PathBuf::from(path)
}

fn expand_vars(path: &str) -> String {
    static VAR: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\$(?:([a-zA-Z0-9_]+)|\{([^}]*)\})").unwrap());
    VAR.replace_all(path, |c: &Captures<'_>| {
        let name = c.get(1).or_else(|| c.get(2)).unwrap().as_str();
        env::var(name).unwrap_or_else(|_| c[0].to_owned())
    })
    .into_owned()
}

pub fn resolve_path(path: &str, extensions: Option<&[String]>) -> Result<PathBuf, SandboxDenied> {
    let expanded = PathBuf::from(expand_vars(&expand_user(path).to_string_lossy()));
    let expanded = if expanded.is_absolute() {
        expanded
    } else {
        get_working_dir().join(expanded)
    };
    let candidate = if sandbox_roots().is_none() {
        lexical_normalize(&expanded)
    } else {
        expanded
    };
    let resolved = checked_path(&candidate)?;
    let name = candidate.file_name().unwrap_or_default().to_string_lossy();
    if resolved.exists()
        || candidate.extension().is_some_and(|s| !s.is_empty())
        || name.starts_with('.')
    {
        return Ok(resolved);
    }
    let allowed = extensions.map(|es| es.iter().map(|s| s.to_lowercase()).collect::<HashSet<_>>());
    let Ok(parent) = checked_path(candidate.parent().unwrap_or(Path::new("."))) else {
        return Ok(resolved);
    };
    let Ok(entries) = fs::read_dir(parent) else {
        return Ok(resolved);
    };
    let prefix = format!("{name}.").as_str().case_fold().collect::<String>();
    let mut files = vec![];
    for entry in entries {
        let Ok(entry) = entry else {
            return Ok(resolved);
        };
        let child = entry.path();
        let lower_name = entry
            .file_name()
            .to_string_lossy()
            .as_ref()
            .case_fold()
            .collect::<String>();
        if !lower_name.starts_with(&prefix) {
            continue;
        }
        if let Some(allowed) = &allowed {
            let suffix = child
                .extension()
                .filter(|s| !s.is_empty())
                .map(|s| format!(".{}", s.to_string_lossy().to_lowercase()))
                .unwrap_or_default();
            if !allowed.contains(&suffix) {
                continue;
            }
        }
        let Ok(target) = checked_path(&child) else {
            continue;
        };
        if target.is_file() {
            let mismatch = child.file_stem() != candidate.file_name();
            files.push((mismatch, lower_name, child));
        }
    }
    if let Some((_, _, path)) = files
        .into_iter()
        .min_by(|a, b| (&a.0, &a.1).cmp(&(&b.0, &b.1)))
    {
        return checked_path(&path);
    }
    Ok(resolved)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sandbox_nested_restores_and_sorts_extension_candidates() {
        let temp = tempfile::tempdir().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        for f in ["File.md", "file.txt", "file.extra.txt"] {
            fs::write(dir.join(f), "x").unwrap();
        }
        use_working_dir(&dir, || {
            use_sandbox(Some(vec![dir.clone()]), || {
                assert_eq!(resolve_path("file", None).unwrap(), dir.join("file.txt"));
                assert_eq!(
                    resolve_path("file", Some(&[".MD".into()])).unwrap(),
                    dir.join("File.md")
                );
                assert!(resolve_path("../escape", None).is_err());
                assert_eq!(
                    resolve_path("missing/a/../b", None).unwrap(),
                    dir.join("missing/b")
                );
                use_sandbox(None, || assert!(sandbox_roots().is_none()));
                assert!(sandbox_roots().is_some());
            })
        });
        assert!(sandbox_roots().is_none());
    }
    #[cfg(unix)]
    #[test]
    fn rejects_dangling_links_outside_the_sandbox() {
        use std::os::unix::fs::symlink;
        let temp = tempfile::tempdir().unwrap();
        let dir = temp.path().canonicalize().unwrap();
        symlink("../not-here", dir.join("link")).unwrap();
        symlink("loop", dir.join("loop")).unwrap();
        use_sandbox(Some(vec![dir.clone()]), || {
            assert!(checked_path(&dir.join("link")).is_err());
            assert!(checked_path(&dir.join("loop")).is_err());
            assert!(checked_path(&dir.join("link/child")).is_err());
        });
    }
}
