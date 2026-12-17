//! Paths shared by the runtime, settings adapters and local repositories.
use super::super::persistence::settings_store::{expanduser, resolve_base_dir, resolve_non_strict};
use std::{
    env, fs, io,
    path::{Component, Path, PathBuf},
    sync::{LazyLock, Mutex},
};

fn _resolve_base_dir() -> PathBuf {
    resolve_base_dir()
}

include!(concat!(env!("OUT_DIR"), "/necli_bundle.rs"));

static RESOURCE_DIR: Mutex<Option<tempfile::TempDir>> = Mutex::new(None);

fn unpack_bundle(base: &Path) -> io::Result<()> {
    let root = base.join("src");
    for &(name, data) in PACKAGED_RESOURCES {
        let destination = root.join(name);
        if let Some(parent) = destination.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(destination, data)?;
    }
    Ok(())
}

fn packed_bundle_root() -> io::Result<PathBuf> {
    let mut slot = RESOURCE_DIR
        .lock()
        .map_err(|_| io::Error::other("NeCLI resource lock poisoned"))?;
    if let Some(directory) = slot.as_ref() {
        return Ok(directory.path().join("src/necli/resources/bundle"));
    }
    let directory = tempfile::Builder::new().prefix("necli-assets-").tempdir()?;
    unpack_bundle(directory.path())?;
    let root = directory.path().join("src/necli/resources/bundle");
    *slot = Some(directory);
    Ok(root)
}

pub fn resource_path(parts: &[&str]) -> PathBuf {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("src");
    if let Some(("_bundle", tail)) = parts.split_first().map(|(head, tail)| (*head, tail)) {
        let bundle = root.join("resources/bundle");
        let bundle = if bundle.is_dir()
            && super::super::persistence::settings_store::developer_checkout_dir().is_some()
        {
            bundle
        } else {
            packed_bundle_root().unwrap_or_else(|error| {
                log::warn!("Failed to unpack bundled NeCLI resources: {error}");
                bundle
            })
        };
        return bundle.join(tail.iter().collect::<PathBuf>());
    }
    // Keep source-relative lookups written for the previous module layout.
    let parts = parts.strip_prefix(&["necli"]).unwrap_or(parts);
    root.join(parts.iter().collect::<PathBuf>())
}

/// Release the per-process deployed bundle after all frontends have shut down.
pub fn cleanup_packaged_resources() {
    if let Ok(mut slot) = RESOURCE_DIR.lock() {
        slot.take();
    }
}

pub static BASE_DIR: LazyLock<PathBuf> = LazyLock::new(_resolve_base_dir);
pub static SESSIONS_DIR: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("sessions"));
pub static USER_SKILLS_DIR: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("skills"));
pub static SUBAGENTS_DIR: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("subagents"));
pub static CONFIG_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("config.json"));
pub static APIS_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("apis.json"));
pub static CHATGPT_AUTH_FILE: LazyLock<PathBuf> =
    LazyLock::new(|| BASE_DIR.join("chatgpt_auth.json"));
pub static UI_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("ui.toml"));
pub static HOOKS_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("hooks.json"));
pub static USER_PROMPT_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("user_prompt.md"));
pub static USER_PROMPTS_DIR: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("prompts"));

pub fn is_protected_path(path: impl AsRef<Path>) -> bool {
    let path = path.as_ref();
    let raw = path.to_string_lossy();
    let mut chars = raw.chars();
    let windows = cfg!(windows)
        || (chars.next().is_some_and(char::is_alphabetic)
            && chars.next() == Some(':')
            && matches!(chars.next(), Some('/' | '\\')))
        || raw.starts_with("\\\\");
    let normalized = if windows {
        raw.replace('\\', "/").trim_end_matches('/').to_lowercase()
    } else {
        let abs = if path.is_absolute() {
            path.to_owned()
        } else {
            env::current_dir().unwrap_or_default().join(path)
        };
        let mut out = PathBuf::new();
        // abspath is lexical; it must not dereference symlinks.
        for part in abs.components() {
            match part {
                Component::ParentDir => {
                    out.pop();
                }
                Component::CurDir => {}
                _ => out.push(part.as_os_str()),
            }
        }
        let mut s = out.to_string_lossy().trim_end_matches('/').to_string();
        if raw.starts_with("//") && !raw.starts_with("///") && !s.is_empty() {
            s.insert(0, '/');
        }
        s
    };
    for root in [
        "/etc", "/usr", "/bin", "/sbin", "/boot", "/lib", "/var/lib", "/System", "/Library",
        "/Windows",
    ] {
        let target = if windows {
            root.to_lowercase()
        } else {
            root.to_owned()
        };
        if normalized == target || normalized.starts_with(&format!("{target}/")) {
            return true;
        }
    }
    let parts: Vec<_> = normalized.split('/').collect();
    if parts.len() > 1 && parts[0].ends_with(':') && parts[1] == "windows" {
        return true;
    }
    let last = parts.last().unwrap();
    parts.contains(&".ssh") || *last == ".env" || last.starts_with(".env.")
}

pub(crate) fn child_name(name: &str) -> Option<&str> {
    let raw = name.trim();
    if matches!(raw, "" | "." | "..") || raw.contains(['\0', '/', '\\', '\n', '\r']) {
        return None;
    }
    Some(raw)
}

/// Session and payload names identify unique owners. Unlike a generic
/// resource path, even a link to a sibling inside the base is an alias.
pub(crate) fn direct_child_path(base: &Path, name: &str) -> Option<PathBuf> {
    let name = child_name(name)?;
    let base = resolve_non_strict(&expanduser(base).ok()?).ok()?;
    let path = base.join(name);
    if path.parent() != Some(base.as_path()) {
        return None;
    }
    match fs::symlink_metadata(&path) {
        Ok(info) if !info.is_symlink() => Some(path),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Some(path),
        _ => None,
    }
}

pub fn safe_child_path(base: &Path, name: &str) -> Option<PathBuf> {
    let raw = child_name(name)?;
    let base_resolved = resolve_non_strict(&expanduser(base).ok()?).ok()?;
    let candidate = resolve_non_strict(&expanduser(&base.join(raw)).ok()?).ok()?;
    candidate.starts_with(base_resolved).then_some(candidate)
}

pub(crate) fn copytree(src: &Path, dst: &Path) -> io::Result<()> {
    fs::create_dir(dst)?;
    for item in fs::read_dir(src)? {
        let entry = item?;
        let source = entry.path();
        let target = dst.join(entry.file_name());
        if source.is_dir() {
            copytree(&source, &target)?;
        } else {
            fs::copy(source, target)?;
        }
    }
    fs::set_permissions(dst, fs::metadata(src)?.permissions())
}

fn warn(msg: String, on_warning: &mut Option<&mut dyn FnMut(&str)>) {
    if let Some(cb) = on_warning {
        cb(&msg);
    } else {
        log::warn!("{msg}");
    }
}

type CopyTree<'a> = &'a dyn Fn(&Path, &Path) -> io::Result<()>;

fn _seed_bundled(
    src: &Path,
    dst: &Path,
    copy: CopyTree<'_>,
    on_warning: &mut Option<&mut dyn FnMut(&str)>,
) {
    if !src.exists() || dst.exists() {
        return;
    }
    if let Err(exc) = copy(src, dst) {
        warn(
            format!(
                "Failed to seed bundled resource {} to {}: {exc}",
                src.display(),
                dst.display()
            ),
            on_warning,
        );
    }
}

fn _migrate_user_skills(
    skills: &Path,
    on_warning: &mut Option<&mut dyn FnMut(&str)>,
) -> io::Result<()> {
    let legacy = skills.join("user");
    if legacy.is_symlink() || !legacy.is_dir() || legacy.join("SKILL.md").is_file() {
        return Ok(());
    }
    let mut conflicts = Vec::new();
    let mut entries = fs::read_dir(&legacy)?
        .map(|e| e.map(|e| e.path()))
        .collect::<io::Result<Vec<_>>>()?;
    entries.sort();
    for entry in entries {
        let name = entry.file_name().unwrap();
        let target = skills.join(name);
        if target.exists() || target.is_symlink() {
            conflicts.push(name.to_string_lossy().into_owned());
        } else {
            fs::rename(&entry, &target)?;
        }
    }
    if conflicts.is_empty() {
        fs::remove_dir(&legacy)?;
    } else {
        warn(
            format!(
                "Skills left in {} because their destinations already exist: {}",
                legacy.display(),
                conflicts.join(", ")
            ),
            on_warning,
        );
    }
    Ok(())
}

pub fn ensure_dirs(on_warning: Option<&mut dyn FnMut(&str)>) -> io::Result<()> {
    ensure_dirs_at(
        &BASE_DIR,
        &resource_path(&["_bundle", "agents"]),
        None,
        on_warning,
    )
}

/// Explicit roots let each invocation exercise setup without global overrides.
pub fn ensure_dirs_at(
    base: &Path,
    bundled_agents: &Path,
    copy: Option<CopyTree<'_>>,
    mut on_warning: Option<&mut dyn FnMut(&str)>,
) -> io::Result<()> {
    fs::create_dir_all(base)?;
    fs::create_dir_all(base.join("sessions"))?;
    _seed_bundled(
        bundled_agents,
        &base.join("agents"),
        copy.unwrap_or(&copytree),
        &mut on_warning,
    );
    let skills = base.join("skills");
    fs::create_dir_all(&skills)?;
    _migrate_user_skills(&skills, &mut on_warning)?;
    fs::create_dir_all(base.join("subagents"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn path_boundaries_work_across_platform_spellings() {
        for p in [
            "/usr/lib/bin",
            "/var/lib",
            r"C:\WINDOWS\Fonts",
            r"\\server\share\.SSH\key",
            "dir/.env.local",
            ".ssh/file",
        ] {
            assert!(is_protected_path(p), "{p}");
        }
        for p in [
            "/usrx/bin",
            "/var/library",
            "dir/.env_example",
            "/tmp/file",
            "file.env",
        ] {
            assert!(!is_protected_path(p), "{p}");
        }
        assert!(resource_path(&["_bundle", "a"]).ends_with("resources/bundle/a"));
    }
    #[test]
    fn child_rejects_bad_names_and_escaping_dangling_links() -> io::Result<()> {
        let temp = tempfile::tempdir()?;
        let base = temp.path().join("base");
        fs::create_dir(&base)?;
        for name in ["", " .. ", ".", "../x", "dir\\file", "a\0b", "foo\nbar"] {
            assert!(safe_child_path(&base, name).is_none());
        }
        assert_eq!(
            safe_child_path(&base, " one ").unwrap(),
            base.canonicalize()?.join("one")
        );
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("../missing", base.join("escape"))?;
            std::os::unix::fs::symlink("nested/missing", base.join("internal"))?;
            assert!(safe_child_path(&base, "escape").is_none());
            assert_eq!(
                safe_child_path(&base, "internal").unwrap(),
                base.canonicalize()?.join("nested/missing")
            );
        }
        Ok(())
    }
    #[test]
    fn migration_never_clobbers_existing_skills() -> io::Result<()> {
        let temp = tempfile::tempdir()?;
        let base = temp.path();
        fs::create_dir(base.join("user"))?;
        fs::write(base.join("user/old"), "old")?;
        fs::write(base.join("user/conflict"), "old")?;
        fs::write(base.join("conflict"), "new")?;
        let mut msg = String::new();
        _migrate_user_skills(base, &mut Some(&mut |s| msg.push_str(s)))?;
        assert!(msg.ends_with("already exist: conflict"));
        assert_eq!(fs::read_to_string(base.join("conflict"))?, "new");
        assert_eq!(fs::read_to_string(base.join("old"))?, "old");
        assert!(base.join("user/conflict").exists());
        Ok(())
    }
}

#[cfg(test)]
mod packaged_resources_tests {
    use super::*;
    #[test]
    fn unpacked_resources_match_the_bundled_bytes_without_a_checkout() {
        let directory = tempfile::tempdir().unwrap();
        unpack_bundle(directory.path()).unwrap();
        assert!(PACKAGED_RESOURCES.len() > 10);
        for &(name, expected) in PACKAGED_RESOURCES {
            assert_eq!(
                fs::read(directory.path().join("src").join(name)).unwrap(),
                expected,
                "resource {name}"
            );
        }
        let bundle = directory.path().join("src/necli/resources/bundle");
        assert!(bundle.join("ui/themes/necli.toml").is_file());
        assert!(bundle.join("agents").is_dir());
    }
}
