//! Runtime defaults; reads publish one revision and writes merge under both locks.
use super::atomic::{atomic_write_json, lock_file};
use crate::core::ports::decisions::SUBQ_API_KEY_SETTING;
use parking_lot::ReentrantMutex;
use serde_json::{json, Map, Value};
use std::{
    cell::RefCell,
    env, fs, io,
    path::{Component, Path, PathBuf},
    sync::LazyLock,
    time::SystemTime,
};

type JsonMap = Map<String, Value>;

/// Equivalent of expanduser for local paths. Never consult a shell.
pub(crate) fn expanduser(path: &Path) -> io::Result<PathBuf> {
    let Some(Component::Normal(first)) = path.components().next() else {
        return Ok(path.into());
    };
    let Some(prefix) = first.to_str().filter(|s| s.starts_with('~')) else {
        return Ok(path.into());
    };
    let home = if prefix == "~" {
        env::home_dir()
    } else {
        #[cfg(unix)]
        {
            fs::read_to_string("/etc/passwd").ok().and_then(|text| {
                text.lines().find_map(|line| {
                    let mut fields = line.split(':');
                    if fields.next()? == &prefix[1..] {
                        fields.nth(4).map(PathBuf::from)
                    } else {
                        None
                    }
                })
            })
        }
        #[cfg(not(unix))]
        {
            env::home_dir().and_then(|p| p.parent().map(|dir| dir.join(&prefix[1..])))
        }
    }
    .ok_or_else(|| io::Error::other("Could not determine home directory"))?;
    Ok(home.join(path.strip_prefix(first).unwrap_or(path)))
}

/// Resolve existing symlinks, including dangling links, before normalizing
/// subsequent parent components. Missing tails are legal in Path.resolve().
pub(crate) fn resolve_non_strict(path: &Path) -> io::Result<PathBuf> {
    fn walk(path: &Path, symlinks: &mut usize) -> io::Result<PathBuf> {
        let mut out = PathBuf::new();
        for part in path.components() {
            match part {
                Component::CurDir => continue,
                Component::ParentDir => {
                    out.pop();
                }
                Component::Normal(name) => {
                    let next = out.join(name);
                    match fs::symlink_metadata(&next) {
                        Ok(m) if m.is_symlink() => {
                            *symlinks += 1;
                            if *symlinks > 40 {
                                return Err(io::Error::other("Too many symbolic links"));
                            }
                            let link = fs::read_link(&next)?;
                            out = walk(&out.join(link), symlinks)?;
                        }
                        Ok(_) => out = next,
                        Err(err)
                            if matches!(
                                err.kind(),
                                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
                            ) =>
                        {
                            out = next
                        }
                        Err(err) => return Err(err),
                    }
                }
                _ => out.push(part.as_os_str()),
            }
        }
        Ok(out)
    }
    let absolute = if path.is_absolute() {
        path.to_owned()
    } else {
        env::current_dir()?.join(path)
    };
    walk(&absolute, &mut 0)
}

/// Resolve the workspace root independently of the current working directory
fn checkout_root(manifest: &Path) -> &Path {
    if let Some(root) = manifest.ancestors().nth(2) {
        if manifest.ends_with("crates/necli")
            && root.join("Cargo.toml").is_file()
            && root.join("crates/necli-core/Cargo.toml").is_file()
        {
            return root;
        }
    }
    manifest
}

pub(crate) fn compiled_checkout_root() -> &'static Path {
    checkout_root(Path::new(env!("CARGO_MANIFEST_DIR")))
}

/// Use checkout-local storage only for executables run from a Cargo build
/// tree. Copying a release binary out of that tree gives installed semantics,
/// even when its old sources happen to remain on the same computer.
pub fn developer_checkout_dir() -> Option<&'static Path> {
    let checkout = Path::new(env!("CARGO_MANIFEST_DIR"));
    if !(checkout.join("Cargo.toml").is_file()
        && checkout.join("src/lib.rs").is_file()
        && checkout.join("src/application/mod.rs").is_file())
    {
        return None;
    }
    let executable = env::current_exe().ok()?;
    let build_profile = Path::new(env!("OUT_DIR"))
        .ancestors()
        .find(|path| path.file_name().is_some_and(|name| name == "build"))
        .and_then(Path::parent);
    let root = compiled_checkout_root();
    if executable.starts_with(root.join("target"))
        || build_profile.is_some_and(|profile| executable.starts_with(profile))
    {
        Some(root)
    } else {
        None
    }
}

pub fn resolve_base_dir() -> PathBuf {
    if let Some(home) = env::var_os("NECLI_HOME").filter(|s| !s.is_empty()) {
        let home = expanduser(Path::new(&home)).expect("NECLI_HOME could not be expanded");
        return resolve_non_strict(&home).expect("NECLI_HOME could not be resolved");
    }
    if let Some(checkout) = developer_checkout_dir() {
        return checkout.join(".data");
    }
    env::home_dir()
        .expect("Could not determine home directory")
        .join(".necli")
}

pub static BASE_DIR: LazyLock<PathBuf> = LazyLock::new(resolve_base_dir);
pub static CONFIG_FILE: LazyLock<PathBuf> = LazyLock::new(|| BASE_DIR.join("config.json"));

static DEFAULT_CONFIG: LazyLock<JsonMap> = LazyLock::new(|| {
    let mut data = JsonMap::new();
    data.insert("model".into(), json!("Claude Opus 5"));
    data.insert("stream_idle_timeout".into(), json!(180));
    data.insert("active_api".into(), json!(""));
    data.insert("active_api_model".into(), json!(""));
    data.insert("mentor_provider".into(), json!(""));
    data.insert("mentor_model".into(), json!(""));
    data.insert("mentor_enabled".into(), json!(false));
    data.insert("mentor_instructions".into(), json!(""));
    data.insert("mentor_max_rounds".into(), json!(10));
    data.insert("helper_provider".into(), json!(""));
    data.insert("helper_model".into(), json!(""));
    data.insert("image_provider".into(), json!(""));
    data.insert("image_model".into(), json!(""));
    data.insert("image_model_mode".into(), json!("fallback"));
    data.insert("groq_transcription_api_key".into(), json!(""));
    data.insert(SUBQ_API_KEY_SETTING.into(), json!(""));
    data.insert("helper_compress".into(), json!(true));
    data.insert("helper_autoprune".into(), json!(true));
    data.insert("helper_recap".into(), json!(true));
    data.insert("helper_poke".into(), json!(false));
    data.insert("helper_reflect".into(), json!(false));
    data.insert("helper_insights".into(), json!(false));
    data.insert("telegram_bot_token".into(), json!(""));
    data.insert("telegram_chat_id".into(), json!(""));
    data.insert("telegram_enabled".into(), json!(false));
    data.insert("telegram_silent_mode".into(), json!(false));
    data.insert("telegram_silent_tool_dump".into(), json!(true));
    data.insert("notifications_enabled".into(), json!(true));
    data.insert("update_check_enabled".into(), json!(true));
    data.insert("disabled_tools".into(), json!([]));
    data.insert("user_prompt_enabled".into(), json!(true));
    data.insert("active_user_prompt".into(), json!(""));
    data.insert("background_autoresume".into(), json!(true));
    data.insert("temperature".into(), json!(null));
    data.insert("max_tokens".into(), json!(0));
    data.insert("reasoning_effort".into(), json!(""));
    data.insert("pro".into(), json!(false));
    data.insert("fast".into(), json!(false));
    data.insert("thinking".into(), json!(false));
    data.insert("proxy".into(), json!(""));
    data.insert("autoprune_enabled".into(), json!(true));
    data.insert("autoprune_mode".into(), json!("all"));
    data.insert("autoprune_file_dedup".into(), json!(true));
    data.insert("autoprune_tool_folding".into(), json!(true));
    data.insert("autoprune_context_compaction".into(), json!(true));
    data.insert("autoprune_safety_compress".into(), json!(true));
    data.insert("autoprune_compress_every_rounds".into(), json!(10));
    data.insert("autoprune_compress_at_tokens".into(), json!(200000));
    data.insert("autoprune_tool_fold_rounds".into(), json!(5));
    data.insert("autoprune_keep_recent_rounds".into(), json!(10));
    data.insert("autoprune_min_context_tokens".into(), json!(100000));
    data.insert("autoprune_safety_percent".into(), json!(90));
    data
});

/// One metadata lookup per refresh, shared by JSON and TOML preferences.
/// Editors can replace a document while preserving its length and mtime.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct FileStamp {
    length: u64,
    modified: SystemTime,
    #[cfg(unix)]
    identity: (u64, u64),
    #[cfg(unix)]
    changed: (i64, i64),
}

impl FileStamp {
    pub(crate) fn read(path: &Path) -> io::Result<Self> {
        Self::from_metadata(&fs::metadata(path)?)
    }

    pub(crate) fn from_metadata(meta: &fs::Metadata) -> io::Result<Self> {
        #[cfg(unix)]
        use std::os::unix::fs::MetadataExt;
        Ok(Self {
            length: meta.len(),
            modified: meta.modified()?,
            #[cfg(unix)]
            identity: (meta.dev(), meta.ino()),
            #[cfg(unix)]
            changed: (meta.ctime(), meta.ctime_nsec()),
        })
    }
}

#[derive(Debug, PartialEq, Eq)]
enum FileRevision {
    Absent,
    Present(FileStamp),
}

fn revision_of(path: &Path) -> io::Result<FileRevision> {
    match FileStamp::read(path) {
        Ok(stamp) => Ok(FileRevision::Present(stamp)),
        Err(e) if e.kind() == io::ErrorKind::NotFound && !path.is_symlink() => {
            Ok(FileRevision::Absent)
        }
        Err(e) => Err(e),
    }
}

/// Read only persisted values. Runtime defaults are never copied into the
/// next write, and explicit keys survive even if equal to a default.
fn read_explicit_config(path: &Path) -> io::Result<JsonMap> {
    let source = match fs::read_to_string(path) {
        Ok(source) => source,
        Err(e) if e.kind() == io::ErrorKind::NotFound && !path.is_symlink() => {
            return Ok(JsonMap::new());
        }
        Err(e) => return Err(e),
    };
    let value = crate::core::json_parser::loads_file_text(&source)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let Value::Object(data) = value else {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "root must be a JSON object",
        ));
    };
    Ok(data)
}

fn with_defaults(data: JsonMap) -> JsonMap {
    let mut merged = DEFAULT_CONFIG.clone();
    merged.extend(data);
    merged
}

/// Only readers may use a cached snapshot. In particular, a failed read can
/// keep showing the last healthy revision but can never seed a later write.
#[derive(Default)]
struct ConfigState {
    cache: Option<JsonMap>,
    path: Option<PathBuf>,
    revision: Option<FileRevision>,
}

static CONFIG_LOCK: ReentrantMutex<RefCell<ConfigState>> =
    ReentrantMutex::new(RefCell::new(ConfigState {
        cache: None,
        path: None,
        revision: None,
    }));

impl ConfigState {
    fn load(&mut self, path: &Path) -> &JsonMap {
        let revision = revision_of(path).ok();
        let same_path = self.path.as_deref() == Some(path);
        if !same_path || revision.is_none() || revision != self.revision {
            self.path = Some(path.to_owned());
            self.revision = revision;
            match read_explicit_config(path) {
                Ok(data) => self.cache = Some(with_defaults(data)),
                Err(error) => {
                    log::warn!("Config load failed for {}: {error}", path.display());
                    if !same_path {
                        self.cache = None;
                    }
                }
            }
        }
        self.cache.get_or_insert_with(|| DEFAULT_CONFIG.clone())
    }
}

/// Read the actual bytes under the process and file locks, even if a different
/// editor preserved the previous file's size and modification time. A stale
/// read cache must never replace unrelated settings or revive removed keys.
fn update_config<R>(
    path: &Path,
    edit: impl FnOnce(&mut JsonMap) -> io::Result<R>,
) -> io::Result<Option<R>> {
    let guard = CONFIG_LOCK.lock();
    let _file = lock_file(path.with_extension("lock"))?;
    let mut data = match read_explicit_config(path) {
        Ok(data) => data,
        Err(error) => {
            log::warn!(
                "Refusing to overwrite unreadable config {}: {error}",
                path.display()
            );
            return Ok(None);
        }
    };
    let result = edit(&mut data)?;
    atomic_write_json(path, &data)?;
    let mut state = guard.borrow_mut();
    state.path = Some(path.to_owned());
    state.cache = Some(with_defaults(data));
    // Revalidate against disk on the next read. An external edit can
    // race a post-rename stat, so never guess the revision here.
    state.revision = None;
    Ok(Some(result))
}

fn refused_update() -> io::Error {
    io::Error::new(
        io::ErrorKind::InvalidData,
        "Cannot update unreadable config.json",
    )
}

pub fn get(key: &str, default: Value) -> Value {
    let guard = CONFIG_LOCK.lock();
    let mut state = guard.borrow_mut();
    read_value(state.load(&CONFIG_FILE), key, default)
}

pub fn snapshot() -> JsonMap {
    let guard = CONFIG_LOCK.lock();
    let mut state = guard.borrow_mut();
    state.load(&CONFIG_FILE).clone()
}

pub fn read_value(data: &JsonMap, key: &str, default: Value) -> Value {
    match data.get(key) {
        Some(value) if default.is_null() || value.is_null() || same_json_type(value, &default) => {
            value.clone()
        }
        _ => default,
    }
}

fn same_json_type(value: &Value, default: &Value) -> bool {
    std::mem::discriminant(value) == std::mem::discriminant(default)
}

/// A failed edit leaves the on-disk snapshot and shared cache untouched.
pub fn edit_object<R>(
    key: &str,
    edit: impl FnOnce(&mut JsonMap) -> io::Result<R>,
) -> io::Result<R> {
    update_config(&CONFIG_FILE, |cfg| {
        let value = cfg.entry(key).or_insert_with(|| {
            DEFAULT_CONFIG
                .get(key)
                .cloned()
                .unwrap_or_else(|| json!({}))
        });
        let object = value.as_object_mut().ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                format!("Expected an object for {key}"),
            )
        })?;
        edit(object)
    })?
    .ok_or_else(refused_update)
}

pub fn set_values(values: JsonMap) -> io::Result<bool> {
    let keys = log::log_enabled!(log::Level::Debug)
        .then(|| values.keys().cloned().collect::<Vec<_>>().join(", "));
    let saved = update_config(&CONFIG_FILE, |cfg| {
        cfg.extend(values);
        Ok(())
    })?
    .is_some();
    if let Some(keys) = keys.filter(|_| saved) {
        log::debug!("Config set: {keys}");
    }
    Ok(saved)
}

/// Unlike the compatibility facade, fallible ports must distinguish a
/// refused write from a successful change before updating live state.
pub(crate) fn commit_values(values: JsonMap) -> io::Result<()> {
    set_values(values)?.then_some(()).ok_or_else(refused_update)
}

pub fn set_value(key: &str, value: Value) -> io::Result<()> {
    set_values(JsonMap::from_iter([(key.into(), value)]))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn standalone_crate_keeps_its_own_profile() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let manifest = dir.path().join("crates/necli");
        fs::write(dir.path().join("Cargo.toml"), "")?;
        assert_eq!(checkout_root(&manifest), manifest);
        Ok(())
    }

    #[test]
    fn workspace_build_uses_the_repository_profile() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .ancestors()
            .nth(2)
            .unwrap();
        assert_eq!(developer_checkout_dir(), Some(root));
        if env::var_os("NECLI_HOME").is_none() {
            assert_eq!(resolve_base_dir(), root.join(".data"));
        }
    }

    #[test]
    fn oversized_config_integer_keeps_the_last_readable_revision() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("config.json");
        let mut state = ConfigState::default();
        atomic_write_json(&path, &json!({"model":"stored"}))?;
        let healthy = state.load(&path).clone();
        let invalid = format!(r#"{{"max_tokens":{}}}"#, "9".repeat(4301));
        fs::write(&path, &invalid)?;
        assert_eq!(state.load(&path), &healthy);
        assert!(update_config(&path, |_| Ok(()))?.is_none());
        assert_eq!(fs::read_to_string(path)?, invalid);
        Ok(())
    }

    #[test]
    fn typed_reads_isolate_collections_and_do_not_confuse_booleans() {
        let vals = json!({"a": 2, "b": true, "c": null, "m": {"a":42}});
        let data = vals.as_object().unwrap();
        assert_eq!(read_value(data, "a", json!(false)), false);
        assert_eq!(read_value(data, "a", json!(0.5)), 2);
        assert_eq!(read_value(data, "b", json!(5)), 5);
        assert_eq!(read_value(data, "c", json!(5)), Value::Null);
        let mut v = read_value(data, "m", Value::Null);
        v["a"] = json!(0);
        assert_eq!(data["m"]["a"], 42);
    }

    #[test]
    fn retain_last_healthy_revision_and_protect_damaged_configuration() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let p = dir.path().join("config.json");
        let mut state = ConfigState::default();
        assert_eq!(state.load(&p)["stream_idle_timeout"], 180);
        atomic_write_json(&p, &json!({"model":"test","custom":[1]}))?;
        let saved = state.load(&p).clone();
        assert_eq!(saved["model"], "test");
        assert_eq!(saved["autoprune_mode"], "all");
        atomic_write_json(&p, &json!([]))?;
        assert_eq!(state.load(&p), &saved);
        assert!(update_config(&p, |_| Ok(()))?.is_none());
        assert_eq!(fs::read_to_string(&p)?, "[]");
        atomic_write_json(&p, &json!({"model":"fixed"}))?;
        assert_eq!(state.load(&p)["model"], "fixed");
        assert!(update_config(&p, |cfg| {
            *cfg = saved;
            Ok(())
        })?
        .is_some());
        assert_eq!(state.load(&p)["custom"], json!([1]));
        Ok(())
    }
}
