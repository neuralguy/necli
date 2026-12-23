//! Workflow source snapshots, generation registration and durable run metadata.
use super::{
    atomic::{atomic_write_bytes, atomic_write_json, lock_file},
    settings_store::resolve_non_strict,
};
use crate::application::agent::subagents::store::SubagentStore;
use crate::core::{
    model_mapper::json_dumps,
    models::{
        primitives::JsonMap,
        subagents::{SubagentResult, SubagentTask},
    },
};
use chrono::{SecondsFormat, Utc};
use futures::future::BoxFuture;
use indexmap::{IndexMap, IndexSet};
use parking_lot::Mutex;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fmt::Write as _,
    fs::{self, File},
    io::{self, Read},
    path::{Path, PathBuf},
};
use uuid::Uuid;
const INVALID: &str =
    "Workflow source must be a regular .rs or .workflow file inside .necli/workflow";
const OUTSIDE: &str = "Workflow path must stay inside the project's .necli/workflow directory";
fn native_workflow_path(path: &Path) -> bool {
    path.extension()
        .and_then(std::ffi::OsStr::to_str)
        .is_some_and(|ext| matches!(ext, "rs" | "workflow"))
}
fn err(e: impl ToString) -> String {
    e.to_string()
}
fn read_json(path: &Path) -> Result<Value, String> {
    serde_json::from_slice(&fs::read(path).map_err(err)?).map_err(err)
}
fn timestamp() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Micros, false)
}
fn hash(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
fn uuid() -> String {
    Uuid::new_v4().simple().to_string()
}
fn is_id(value: &str) -> bool {
    value
        .strip_prefix("wf-")
        .is_some_and(|s| s.len() == 16 && s.chars().all(|c| matches!(c,'0'..='9'|'a'..='f')))
}
#[cfg(unix)]
fn _read_source(root: &Path, source: &Path) -> io::Result<Vec<u8>> {
    use std::{
        ffi::CString,
        os::unix::{
            ffi::OsStrExt,
            io::{AsRawFd, FromRawFd},
        },
        path::Component,
    };
    #[allow(unsafe_code)]
    fn open_at(dir: &File, component: &std::ffi::OsStr, flags: i32) -> io::Result<File> {
        let name = CString::new(component.as_bytes())?;
        // SAFETY: the parent descriptor remains open; name is NUL terminated.
        // O_CREAT is not used. Only a fresh nonnegative descriptor is adopted.
        let fd = unsafe {
            libc::openat(
                dir.as_raw_fd(),
                name.as_ptr(),
                flags | libc::O_NOFOLLOW | libc::O_CLOEXEC,
            )
        };
        if fd < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(unsafe { File::from_raw_fd(fd) })
    }
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, INVALID);
    if !source.starts_with(root) || !root.is_absolute() {
        return Err(invalid());
    }
    let mut directory = File::open("/")?;
    for component in source.parent().ok_or_else(invalid)?.components() {
        match component {
            Component::RootDir => continue,
            Component::Normal(name) => {
                directory = open_at(&directory, name, libc::O_RDONLY | libc::O_DIRECTORY)?
            }
            _ => return Err(invalid()),
        }
    }
    let mut file = open_at(
        &directory,
        source.file_name().ok_or_else(invalid)?,
        libc::O_RDONLY | libc::O_NONBLOCK,
    )?;
    if !file.metadata()?.is_file() {
        return Err(invalid());
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes)?;
    Ok(bytes)
}
#[cfg(not(unix))]
fn _read_source(root: &Path, source: &Path) -> io::Result<Vec<u8>> {
    let mut file = File::open(source)?;
    if !source.starts_with(root) || !file.metadata()?.is_file() || source.canonicalize()? != source
    {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, INVALID));
    }
    let mut bytes = Vec::new();
    file.read_to_end(&mut bytes)?;
    Ok(bytes)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct WorkflowSource {
    pub project: PathBuf,
    pub filename: PathBuf,
    pub content: Vec<u8>,
    pub workflow_id: Option<String>,
}
impl WorkflowSource {
    pub fn sha256(&self) -> String {
        hash(&self.content)
    }
}
#[derive(Clone, Debug)]
pub struct WorkflowRepository {
    pub root: PathBuf,
}
impl WorkflowRepository {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }
    pub fn read(
        &self,
        reference: &str,
        working_directory: &Path,
    ) -> Result<WorkflowSource, String> {
        let project = working_directory.canonicalize().map_err(err)?;
        let (workflow_id, path, root) = if is_id(reference) {
            let path = self.root.join(reference).join("manifest.json");
            let raw = fs::read(path).map_err(|e| {
                if e.kind() == io::ErrorKind::NotFound {
                    format!("Unknown workflow ID: {reference}")
                } else {
                    err(e)
                }
            })?;
            let record: Value = serde_json::from_slice(&raw).map_err(err)?;
            let path = PathBuf::from(
                record["source_path"]
                    .as_str()
                    .ok_or("missing source_path")?,
            );
            let root = path
                .ancestors()
                .skip(1)
                .find(|p| {
                    p.file_name().is_some_and(|s| s == "workflow")
                        && p.parent()
                            .and_then(Path::file_name)
                            .is_some_and(|s| s == ".necli")
                })
                .map(Path::to_owned);
            (Some(reference.to_owned()), path, root.ok_or(OUTSIDE)?)
        } else {
            let root = project.join(".necli/workflow");
            let path = if Path::new(reference).file_name() == Some(reference.as_ref()) {
                root.join(reference)
            } else {
                project.join(reference)
            };
            (None, path, root)
        };
        if !native_workflow_path(&path) {
            return Err(
                "Expected a workflow ID, .rs source, or native .workflow inside .necli/workflow"
                    .into(),
            );
        }
        let source = resolve_non_strict(&path).map_err(err)?;
        if resolve_non_strict(&root).map_err(err)? != root
            || !source.starts_with(&root)
            || !native_workflow_path(&source)
            || source.extension() != path.extension()
            || workflow_id.is_some() && source != path
        {
            return Err(OUTSIDE.into());
        }
        let content = _read_source(&root, &source).map_err(|e| {
            if e.kind() == io::ErrorKind::InvalidInput {
                INVALID.into()
            } else {
                format!("Cannot read workflow source {}: {e}", source.display())
            }
        })?;
        Ok(WorkflowSource {
            project,
            filename: source,
            content,
            workflow_id,
        })
    }
    pub fn register(&self, source: &WorkflowSource) -> Result<(String, String), String> {
        fs::create_dir_all(&self.root).map_err(err)?;
        let _lock = lock_file(self.root.join(".registration.lock")).map_err(err)?;
        let mut id = source.workflow_id.clone();
        if id.is_none() {
            for item in fs::read_dir(&self.root).map_err(err)? {
                let item = item.map_err(err)?;
                if !item.file_name().to_string_lossy().starts_with("wf-") {
                    continue;
                }
                let manifest = item.path().join("manifest.json");
                if !manifest.is_file() {
                    continue;
                }
                let record = read_json(&manifest)?;
                if record["source_path"].as_str() == source.filename.to_str() {
                    id = Some(
                        record["workflow_id"]
                            .as_str()
                            .ok_or("missing workflow_id")?
                            .to_owned(),
                    );
                    break;
                }
            }
        }
        let id = match id {
            None => {
                let id = format!("wf-{}", &uuid()[..16]);
                fs::create_dir(self.root.join(&id)).map_err(err)?;
                id
            }
            Some(id) if is_id(&id) => id,
            Some(id) => return Err(format!("Unknown workflow ID: {id}")),
        };
        let directory = self.root.join(&id);
        if directory.is_symlink() {
            return Err(OUTSIDE.into());
        }
        let manifest = directory.join("manifest.json");
        let extension = source
            .filename
            .extension()
            .and_then(std::ffi::OsStr::to_str)
            .filter(|ext| matches!(*ext, "rs" | "workflow"))
            .ok_or(INVALID)?;
        let destination = directory.join(format!("workflow.{extension}"));
        let script_hash = source.sha256();
        if manifest.is_file() {
            let record = read_json(&manifest)?;
            if record["script_sha256"] == script_hash
                && destination.is_file()
                && fs::read(&destination).map_err(err)? == source.content
            {
                return Ok((
                    id,
                    record["cache_generation"]
                        .as_str()
                        .ok_or("missing cache_generation")?
                        .to_owned(),
                ));
            }
        }
        let generation = uuid();
        atomic_write_bytes(destination, &source.content).map_err(err)?;
        atomic_write_json(manifest,&json!({"workflow_id":id,"source_path":source.filename,"script_sha256":script_hash,"cache_generation":generation})).map_err(err)?;
        Ok((id, generation))
    }
}
/// Escape non-ASCII characters when hashing workflow inputs.
fn ascii_json(value: &Value) -> String {
    let mut escaped = String::new();
    for ch in json_dumps(value, true).chars() {
        if ch < '\x7f' {
            escaped.push(ch);
        } else {
            for unit in ch.encode_utf16(&mut [0u16; 2]) {
                let _ = write!(escaped, "\\u{unit:04x}");
            }
        }
    }
    escaped
}
pub struct WorkflowRunStore {
    pub run_directory: PathBuf,
    pub cache: PathBuf,
    pub cache_keys: IndexMap<i64, String>,
    pub origins: IndexMap<i64, String>,
    pub progress_path: PathBuf,
    pub shared_path: PathBuf,
    pub tasks: IndexMap<i64, (String, SubagentTask, JsonMap)>,
    pub results: IndexMap<i64, SubagentResult>,
    pub metadata: JsonMap,
    pub report_path: PathBuf,
}
impl WorkflowRunStore {
    pub fn new(
        directory: PathBuf,
        cache: PathBuf,
        workflow_id: &str,
        run_id: &str,
        source: &WorkflowSource,
    ) -> Result<Self, String> {
        if let Some(parent) = directory.parent() {
            fs::create_dir_all(parent).map_err(err)?;
        }
        fs::create_dir(&directory).map_err(err)?;
        fs::create_dir(directory.join("tasks")).map_err(err)?;
        let metadata=json!({"workflow_id":workflow_id,"run_id":run_id,"project":source.project,"started_at":timestamp(),"finished_at":null,"status":"running","script_sha256":hash(&source.content)}).as_object().unwrap().clone();
        let report_path = directory.join("run.json");
        atomic_write_json(&report_path, &metadata).map_err(err)?;
        Ok(Self {
            progress_path: directory.join("progress.md"),
            shared_path: directory.join("shared.md"),
            cache,
            run_directory: directory,
            tasks: IndexMap::new(),
            results: IndexMap::new(),
            cache_keys: IndexMap::new(),
            origins: IndexMap::new(),
            metadata,
            report_path,
        })
    }
    pub fn append_task(
        &mut self,
        index: i64,
        task_id: &str,
        task: SubagentTask,
        dependencies: JsonMap,
    ) {
        self.tasks
            .insert(index, (task_id.to_owned(), task, dependencies));
    }
    pub fn result_payload(&self, result: &SubagentResult) -> Result<JsonMap, String> {
        let (task_id, task, _) = self
            .tasks
            .get(&result.task_index)
            .ok_or("Unknown task index")?;
        Ok(json!({
            "task_id":task_id,"status":result.status,"report":result.response,"error":result.error,"output":result.output,
            "verdict":result.verdict,"criterion_results":result.criterion_results,"acceptance":task.acceptance,
            "files_changed":result.files_changed,"changed_ranges":result.changed_ranges,"branch":result.branch,
            "worktree_path":result.worktree_path,"commit_sha":result.commit_sha,"commits_count":result.commits_count,
            "diff_stat":result.diff_stat,"has_changes":result.has_changes,
        }).as_object().unwrap().clone())
    }
    pub fn lookup(
        &mut self,
        index: i64,
        task: &SubagentTask,
        settings: (bool, &str),
        base: &str,
        workspace_from: &[i64],
    ) -> Result<Option<(SubagentResult, String)>, String> {
        let order: IndexSet<i64> = task
            .depends_on
            .iter()
            .map(|n| n - 1)
            .chain(workspace_from.iter().copied())
            .collect();
        let inputs = order
            .iter()
            .map(|n| {
                self.origins
                    .get(n)
                    .ok_or_else(|| format!("Unknown dependency: {n}"))
            })
            .collect::<Result<Vec<_>, _>>()?;
        let key=hash(ascii_json(&json!({"version":1,"project":self.metadata["project"],"index":index,"task":task,"settings":settings,"base":base,"workspace_from":workspace_from,"inputs":inputs})).as_bytes());
        self.cache_keys.insert(index, key.clone());
        let raw = match fs::read(self.cache.join(format!("{key}.json"))) {
            Ok(data) => data,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(err(e)),
        };
        let record: Value = serde_json::from_slice(&raw).map_err(err)?;
        let mut result: SubagentResult =
            serde_json::from_value(record["result"].clone()).map_err(err)?;
        result.elapsed = 0.;
        result.iterations = 0;
        result.tokens = 0;
        Ok(Some((
            result,
            record["origin"]
                .as_str()
                .ok_or("missing origin")?
                .to_owned(),
        )))
    }
    pub async fn append(
        &mut self,
        result: SubagentResult,
        cached_from: Option<&str>,
    ) -> Result<(), String> {
        self.append_sync(result, cached_from)
    }
    fn append_sync(
        &mut self,
        result: SubagentResult,
        cached_from: Option<&str>,
    ) -> Result<(), String> {
        let index = result.task_index;
        let (task_id, task, dependencies) = self.tasks.get(&index).ok_or("Unknown task index")?;
        if task_id.is_empty() || task_id.contains(['/', '\\', '\0']) {
            return Err("Invalid task identifier".into());
        }
        let mut payload = self.result_payload(&result)?;
        payload.extend(dependencies.clone());
        payload.extend(json!({"role":task.role,"preset":task.preset,"phase":task.phase,"phase_index":task.phase_index,"brief":task.brief,
            "label":task.label,"model":result.model_label,"iterations":result.iterations,"elapsed":result.elapsed,"cached_from":cached_from}).as_object().unwrap().clone());
        atomic_write_json(
            self.run_directory
                .join("tasks")
                .join(format!("{task_id}.json")),
            &payload,
        )
        .map_err(err)?;
        self.results.insert(index, result.clone());
        self.origins.insert(
            index,
            cached_from
                .filter(|s| !s.is_empty())
                .unwrap_or(task_id)
                .to_owned(),
        );
        if cached_from.is_none() && result.status == "ok" {
            let key = self.cache_keys.get(&index).ok_or("Missing cache key")?;
            atomic_write_json(
                self.cache.join(format!("{key}.json")),
                &json!({"origin":task_id,"result":result}),
            )
            .map_err(err)?;
        }
        Ok(())
    }
    pub fn finish(
        &mut self,
        status: &str,
        summary: Value,
        error: Option<&str>,
        git: Option<JsonMap>,
    ) -> Result<(), String> {
        self.metadata.extend(json!({"status":status,"summary":summary,"error":error,"git":git,"finished_at":timestamp()}).as_object().unwrap().clone());
        atomic_write_json(&self.report_path, &self.metadata).map_err(err)
    }
}

pub struct SharedWorkflowStore(pub Mutex<WorkflowRunStore>);

impl SubagentStore for SharedWorkflowStore {
    fn run_directory(&self) -> PathBuf {
        self.0.lock().run_directory.clone()
    }
    fn progress_path(&self) -> PathBuf {
        self.0.lock().progress_path.clone()
    }
    fn shared_path(&self) -> PathBuf {
        self.0.lock().shared_path.clone()
    }
    fn initialize(&self, _total: i64) -> Result<(), String> {
        // WorkflowRunStore::new already created the task directory and report.
        let store = self.0.lock();
        if store.run_directory.join("tasks").is_dir() && store.report_path.is_file() {
            Ok(())
        } else {
            Err("Workflow run has not been initialized".into())
        }
    }
    fn append(&self, result: SubagentResult, _total: i64) -> BoxFuture<'_, Result<(), String>> {
        Box::pin(async move { self.0.lock().append_sync(result, None) })
    }
}

impl crate::application::agent::subagents::orchestrator::WorkflowStore for SharedWorkflowStore {
    fn lookup(
        &self,
        index: i64,
        task: &SubagentTask,
        settings: (bool, &str),
        base: &str,
        workspace_from: &[i64],
    ) -> Result<Option<(SubagentResult, String)>, String> {
        self.0
            .lock()
            .lookup(index, task, settings, base, workspace_from)
    }
    fn append_cached<'a>(
        &'a self,
        result: SubagentResult,
        cached_from: &'a str,
    ) -> BoxFuture<'a, Result<(), String>> {
        Box::pin(async move { self.0.lock().append_sync(result, Some(cached_from)) })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn cache_generation_is_content_bound_and_restores_only_success() -> Result<(), String> {
        let d = tempfile::tempdir().unwrap();
        let dir = d.path().join(".necli/workflow");
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("task.rs");
        fs::write(&file, b"// revision 1").unwrap();
        let repo = WorkflowRepository::new(d.path().join("storage"));
        let source = repo.read(".necli/workflow/task.rs", d.path())?;
        assert_eq!(repo.read("task.rs", d.path())?, source);
        let (id, gen) = repo.register(&source)?;
        let registered = repo.read(&id, d.path())?;
        assert_eq!(repo.register(&registered)?, (id.clone(), gen.clone()));
        fs::write(&file, b"// revision 2").unwrap();
        assert_ne!(repo.register(&repo.read(&id, d.path())?)?.1, gen);
        let mut store = WorkflowRunStore::new(
            d.path().join("runs/test"),
            d.path().join("cache"),
            &id,
            "test",
            &source,
        )?;
        let task = SubagentTask {
            prompt: "тест".into(),
            ..Default::default()
        };
        store.append_task(0, "abc", task.clone(), JsonMap::new());
        assert!(store
            .lookup(0, &task, (true, "normal"), "base", &[])?
            .is_none());
        let result = SubagentResult {
            response: "ok".into(),
            iterations: 3,
            tokens: 50,
            ..Default::default()
        };
        store.append(result, None).await?;
        let (hit, origin) = store
            .lookup(0, &task, (true, "normal"), "base", &[])?
            .unwrap();
        assert_eq!(origin, "abc");
        assert_eq!((hit.tokens, hit.iterations), (0, 0));
        assert!(store
            .lookup(0, &task, (true, "normal"), "new", &[])?
            .is_none());
        store.finish("ok", json!("done"), None, None)?;
        assert_eq!(read_json(&store.report_path)?["status"], "ok");
        Ok(())
    }
    #[cfg(unix)]
    #[test]
    fn refuses_escaping_or_replaced_paths() {
        let d = tempfile::tempdir().unwrap();
        let root = d.path().join(".necli/workflow");
        fs::create_dir_all(&root).unwrap();
        fs::write(d.path().join("outside.rs"), b"").unwrap();
        std::os::unix::fs::symlink(d.path().join("outside.rs"), root.join("link.rs")).unwrap();
        let repo = WorkflowRepository::new(d.path().join("storage"));
        assert!(repo.read(".necli/workflow/link.rs", d.path()).is_err());
        assert!(_read_source(&root, &root.join("link.rs")).is_err());
    }
}
