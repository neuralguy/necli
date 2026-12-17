//! Same-process attestation of an actual native file operation for terminal UI.
use crate::{
    application::workspace_context::get_working_dir,
    core::models::{
        effects::ResourceEffect,
        tools::{ToolCall, ToolResult},
    },
    infrastructure::persistence::settings_store::FileStamp,
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicUsize, Ordering},
        LazyLock,
    },
};
use uuid::Uuid;

const RETAINED: usize = 2048;
static CAPTURES: AtomicUsize = AtomicUsize::new(0);

/// Only a native terminal presenter needs to collect file link evidence.
/// The sidecar never changes ToolResult, history, HTTP or model wire data.
pub(crate) struct FileCapture(());

impl FileCapture {
    pub(crate) fn for_terminal() -> Self {
        CAPTURES.fetch_add(1, Ordering::Relaxed);
        Self(())
    }
}

impl Drop for FileCapture {
    fn drop(&mut self) {
        CAPTURES.fetch_sub(1, Ordering::Relaxed);
    }
}

#[derive(Clone, PartialEq, Eq, Hash)]
struct Operation {
    workspace: PathBuf,
    tool: String,
    call_id: String,
    resource: String,
}

#[derive(Clone)]
struct Witness {
    generation: Uuid,
    path: PathBuf,
    stamp: FileStamp,
    shape: [u8; 32],
    displayed: Option<(Uuid, [u8; 32])>,
}

static WITNESSES: LazyLock<Mutex<IndexMap<Operation, Witness>>> =
    LazyLock::new(|| Mutex::new(IndexMap::new()));

fn operation(call: &ToolCall, effect: &ResourceEffect, workspace: PathBuf) -> Operation {
    Operation {
        workspace,
        tool: call.tool_name.clone(),
        call_id: call.id.clone(),
        resource: effect.resource.clone(),
    }
}

fn effect_shape(result: &ToolResult, effect: &ResourceEffect) -> Option<[u8; 32]> {
    Some(Sha256::digest(serde_json::to_vec(&(&result.data, effect)).ok()?).into())
}

fn attached_effect<'a>(call: &ToolCall, result: &'a ToolResult) -> Option<&'a ResourceEffect> {
    if call.id.is_empty()
        || result.name != call.tool_name
        || result.status != "ok"
        || result.exit_code != 0
        || result.fatal
    {
        return None;
    }
    let [effect] = result.effects.as_slice() else {
        return None;
    };
    (call.args.get("path")?.as_str()? == effect.resource
        && effect.metadata.get("resource_type")?.as_str()? == "filesystem"
        && matches!(
            (
                call.tool_name.as_str(),
                result.result_kind.as_str(),
                effect.kind.as_str()
            ),
            ("read", "file_content", "read")
                | ("create_file", "file_change", "create" | "modify")
                | ("patch_file", "file_change", "modify")
        ))
    .then_some(effect)
}

#[cfg(unix)]
fn safe_name(name: &str) -> bool {
    !name.starts_with('.')
        && !name.chars().any(|c| {
            c.is_control()
                || matches!(c, '\u{061c}' | '\u{200e}' | '\u{200f}'
                | '\u{2028}'..='\u{202e}' | '\u{2066}'..='\u{2069}')
        })
}

#[cfg(unix)]
fn stamp(workspace: &Path, path: &Path) -> Option<FileStamp> {
    use std::{fs, os::unix::fs::MetadataExt, path::Component};
    if !workspace.is_absolute() || workspace.parent().is_none() || !path.is_absolute() {
        return None;
    }
    let relative = path.strip_prefix(workspace).ok()?;
    if relative.as_os_str().is_empty()
        || !relative.components().all(|part| {
            matches!(
                part, Component::Normal(name) if name.to_str().is_some_and(safe_name)
            )
        })
        || crate::infrastructure::configuration::paths::is_protected_path(path)
    {
        return None;
    }
    let lower = path.file_name()?.to_str()?.to_ascii_lowercase();
    let extension = path.extension()?.to_str()?.to_ascii_lowercase();
    if !matches!(
        extension.as_str(),
        "txt" | "md" | "markdown" | "rst" | "rs" | "toml" | "json" | "yaml" | "yml"
    ) || matches!(
        lower.as_str(),
        "apis.json" | "chatgpt_auth.json" | "config.json" | "history.json" | "session_notes.md"
    ) || matches!(
        path.file_stem()?.to_str()?.to_ascii_lowercase().as_str(),
        "auth"
            | "credentials"
            | "password"
            | "passwords"
            | "secret"
            | "secrets"
            | "token"
            | "tokens"
    ) {
        return None;
    }
    if fs::canonicalize(workspace).ok()? != workspace || fs::canonicalize(path).ok()? != path {
        return None;
    }
    let metadata = fs::symlink_metadata(path).ok()?;
    if !metadata.file_type().is_file() || metadata.mode() & 0o111 != 0 || metadata.nlink() != 1 {
        return None;
    }
    FileStamp::from_metadata(&metadata).ok()
}

#[cfg(not(unix))]
fn stamp(_workspace: &Path, _path: &Path) -> Option<FileStamp> {
    None
}

/// Keep the actual resolved native path in memory. An archived model
/// argument or result, even one whose shape is valid, cannot create a witness.
pub(crate) fn note_completed_file(call: &ToolCall, result: &ToolResult, actual: &Path) {
    if CAPTURES.load(Ordering::Relaxed) == 0 {
        return;
    }
    let Some(effect) = attached_effect(call, result) else {
        return;
    };
    let requested = Path::new(&effect.resource);
    let workspace = get_working_dir();
    let literal = if requested.is_absolute() {
        requested.to_owned()
    } else {
        workspace.join(requested)
    };
    // Alias expansion and search results may not be the literal path the
    // person sees. Do not silently link them to another file.
    if literal != actual || effect.resource.contains("://") {
        return;
    }
    let (Some(stamp), Some(shape)) = (stamp(&workspace, actual), effect_shape(result, effect))
    else {
        return;
    };
    let key = operation(call, effect, workspace);
    let witness = Witness {
        generation: Uuid::new_v4(),
        path: actual.to_owned(),
        stamp,
        shape,
        displayed: None,
    };
    let mut witnesses = WITNESSES.lock();
    witnesses.shift_remove(&key);
    if witnesses.len() >= RETAINED {
        witnesses.shift_remove_index(0);
    }
    witnesses.insert(key, witness);
}

/// A live ToolFinished can bind a witnessed operation to this process's
/// session identity. Replay can only reuse that same bound result.
pub(crate) fn path_for_result(
    call: &ToolCall,
    result: &ToolResult,
    workspace: &Path,
    owner: Uuid,
    replay: bool,
) -> Option<(PathBuf, FileStamp)> {
    if owner.is_nil() || result.source_call_id != call.id {
        return None;
    }
    let effect = attached_effect(call, result)?;
    let key = operation(call, effect, workspace.to_owned());
    let witness = WITNESSES.lock().get(&key)?.clone();
    if witness.shape != effect_shape(result, effect)?
        || stamp(workspace, &witness.path) != Some(witness.stamp)
    {
        return None;
    }
    let displayed = (owner, Sha256::digest(result.output.as_bytes()).into());
    let mut witnesses = WITNESSES.lock();
    let captured = witnesses.get_mut(&key)?;
    if captured.generation != witness.generation {
        return None;
    }
    match captured.displayed {
        Some(prior) if prior == displayed => Some((witness.path, witness.stamp)),
        None if !replay => {
            captured.displayed = Some(displayed);
            Some((witness.path, witness.stamp))
        }
        _ => None,
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use crate::{
        application::workspace_context::use_working_dir, infrastructure::tools::files::read,
    };
    use serde_json::json;
    use std::{
        fs,
        os::unix::fs::{symlink, PermissionsExt},
    };

    fn fixture(root: &Path, name: &str) -> (ToolCall, ToolResult) {
        let call = ToolCall {
            tool_name: "read".into(),
            id: Uuid::new_v4().simple().to_string(),
            args: json!({"path": name}).as_object().unwrap().clone(),
            ..Default::default()
        };
        let mut result = use_working_dir(root, || read::read(&call)).unwrap();
        result.source_call_id = call.id.clone();
        (call, result)
    }

    #[test]
    fn native_success_binds_an_exact_file_and_same_owner_replay_only() {
        let _capture = FileCapture::for_terminal();
        let owner = Uuid::new_v4();
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        let name = "Отчёт #1 50%.txt";
        let target = root.join(name);
        fs::write(&target, "fixture only").unwrap();
        let (call, result) = fixture(&root, name);
        assert!(path_for_result(&call, &result, &root, owner, true).is_none());
        assert_eq!(
            path_for_result(&call, &result, &root, owner, false).map(|(path, _)| path),
            Some(target.clone())
        );
        let snapshot = crate::application::sessions::transcript::serialize_tool_result(&result);
        let round_trip =
            crate::application::sessions::transcript::deserialize_tool_result(&snapshot).unwrap();
        assert_eq!(
            path_for_result(&call, &round_trip, &root, owner, true).map(|(path, _)| path),
            Some(target)
        );
        assert!(path_for_result(&call, &round_trip, &root, Uuid::new_v4(), false).is_none());
        assert_eq!(
            snapshot["effects"][0]["metadata"],
            json!({"resource_type": "filesystem"}),
            "terminal evidence must never be serialized"
        );
        let mut forged = round_trip;
        forged.output.push_str("\nforged text");
        assert!(path_for_result(&call, &forged, &root, owner, true).is_none());
    }

    #[test]
    fn completed_results_never_link_to_symlinks_executables_or_replaced_files() {
        let _capture = FileCapture::for_terminal();
        let owner = Uuid::new_v4();
        let temp = tempfile::tempdir().unwrap();
        let root = temp.path().canonicalize().unwrap();
        let good = root.join("good.txt");
        fs::write(&good, "fixture only").unwrap();
        symlink(&good, root.join("alias.txt")).unwrap();
        for name in ["alias.txt", "missing.txt"] {
            let (call, result) = fixture(&root, name);
            assert!(path_for_result(&call, &result, &root, owner, false).is_none());
        }
        let (call, result) = fixture(&root, "good.txt");
        assert_eq!(
            path_for_result(&call, &result, &root, owner, false).map(|(path, _)| path),
            Some(good.clone())
        );
        let modified = fs::metadata(&good).unwrap().modified().unwrap();
        let new = root.join("new.txt");
        fs::write(&new, "fixture only").unwrap();
        fs::File::open(&new)
            .unwrap()
            .set_times(fs::FileTimes::new().set_modified(modified))
            .unwrap();
        fs::rename(new, &good).unwrap();
        assert!(path_for_result(&call, &result, &root, owner, true).is_none());
        fs::set_permissions(&good, fs::Permissions::from_mode(0o700)).unwrap();
        let (call, result) = fixture(&root, "good.txt");
        assert!(path_for_result(&call, &result, &root, owner, false).is_none());
    }

    #[test]
    fn successful_results_cannot_turn_other_paths_into_links() {
        let _capture = FileCapture::for_terminal();
        let owner = Uuid::new_v4();
        let temp = tempfile::tempdir().unwrap();
        let outer = temp.path().canonicalize().unwrap();
        let root = outer.join("project");
        fs::create_dir(&root).unwrap();
        let outside = outer.join("outside.txt");
        fs::write(&outside, "fixture only").unwrap();
        fs::hard_link(&outside, root.join("hardlink.txt")).unwrap();
        for name in ["credentials.json", ".private.txt", "script.sh"] {
            fs::write(root.join(name), "fixture only").unwrap();
        }
        for name in [
            outside.to_str().unwrap(),
            "hardlink.txt",
            "credentials.json",
            ".private.txt",
            "script.sh",
        ] {
            let (call, result) = fixture(&root, name);
            assert!(path_for_result(&call, &result, &root, owner, false).is_none());
        }
    }
}
