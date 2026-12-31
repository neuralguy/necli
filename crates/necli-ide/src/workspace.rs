use base64::{engine::general_purpose::STANDARD, Engine};
use ignore::WalkBuilder;
use necli_infra::{configuration::paths::BASE_DIR, persistence::atomic::atomic_write_bytes};
use necli_tools::tools::files::read::read_path;
use parking_lot::Mutex;
use regex::RegexBuilder;
use ring::digest::{self, SHA256};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::{Component, Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use tauri::State;

use crate::{blocking, error, Language, Result, SettingsPort};

mod git;

const MAX_TEXT: u64 = 4 * 1024 * 1024;
const MAX_DOCUMENT: u64 = 32 * 1024 * 1024;
const MAX_FILES: usize = 50_000;

pub struct Project {
    root: PathBuf,
    settings: Arc<dyn SettingsPort>,
    trusted: AtomicBool,
    writes: Mutex<()>,
}

pub type Workspace<'a> = State<'a, Arc<Project>>;

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "lowercase")]
pub enum TreeEdit {
    Folder,
    Rename { target: String },
    Delete { folder: bool },
}

fn version_hex(digest: digest::Digest) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut version = String::with_capacity(digest.as_ref().len() * 2);
    for &byte in digest.as_ref() {
        version.push(HEX[usize::from(byte >> 4)] as char);
        version.push(HEX[usize::from(byte & 15)] as char);
    }
    version
}

pub fn hash(data: &[u8]) -> String {
    version_hex(digest::digest(&SHA256, data))
}

fn hidden(name: &str) -> bool {
    matches!(
        name,
        ".git" | ".data" | "node_modules" | "target" | ".venv" | "__pycache__" | ".cache"
    )
}

fn relative(project: &Project, path: &Path) -> Result<String> {
    path.strip_prefix(&project.root)
        .map_err(error)?
        .to_str()
        .map(|name| name.replace(std::path::MAIN_SEPARATOR, "/"))
        .ok_or_else(|| {
            project
                .lang()
                .tr("Путь не в UTF-8", "Path is not valid UTF-8")
                .into()
        })
}

impl Project {
    pub fn new(path: &Path, settings: Arc<dyn SettingsPort>) -> Result<Self> {
        let lang = Language::from_settings(settings.as_ref());
        let root = path.canonicalize().map_err(error)?;
        if !root.is_dir() || root.starts_with(&*BASE_DIR) {
            return Err(lang
                .tr(
                    "Выберите папку проекта вне профиля NeCLI",
                    "Choose a project folder outside the NeCLI profile",
                )
                .into());
        }
        root.to_str()
            .ok_or(lang.tr("Путь не в UTF-8", "Path is not valid UTF-8"))?;
        Ok(Self {
            root,
            settings,
            trusted: AtomicBool::new(false),
            writes: Mutex::new(()),
        })
    }

    pub fn lang(&self) -> Language {
        Language::from_settings(self.settings.as_ref())
    }

    pub fn dir(&self) -> &str {
        self.root.to_str().unwrap()
    }

    pub fn require_trust(&self) -> Result<()> {
        if !self.trusted.load(Ordering::Acquire) {
            return Err(self
                .lang()
                .tr(
                    "Сначала подтвердите доверие к проекту",
                    "Trust the project first",
                )
                .into());
        }
        Ok(())
    }

    pub fn resolve(&self, name: &str) -> Result<PathBuf> {
        self.resolve_in(&self.root, name, true)
    }

    fn resolve_in(&self, root: &Path, name: &str, exclude_profile: bool) -> Result<PathBuf> {
        let mut path = root.to_owned();
        if name.is_empty() || name.contains('\0') {
            return Err(self
                .lang()
                .tr("Не указано имя файла", "File name is missing")
                .into());
        }
        for part in Path::new(name).components() {
            let Component::Normal(part) = part else {
                return Err(self
                    .lang()
                    .tr(
                        "Путь должен быть внутри проекта",
                        "Path must be inside the project",
                    )
                    .into());
            };
            path.push(part);
            if part.eq_ignore_ascii_case(".git")
                || part.eq_ignore_ascii_case(".data")
                || (exclude_profile && path.starts_with(&*BASE_DIR))
            {
                return Err(self
                    .lang()
                    .tr(
                        "Служебный путь недоступен",
                        "Access to this internal path is restricted",
                    )
                    .into());
            }
            match fs::symlink_metadata(&path) {
                Ok(meta) if meta.is_symlink() || (!meta.is_file() && !meta.is_dir()) => {
                    return Err(self
                        .lang()
                        .tr(
                            "Ссылки и специальные файлы не поддерживаются",
                            "Symbolic links and special files are not supported",
                        )
                        .into())
                }
                Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(error(e)),
                _ => {}
            }
        }
        Ok(path)
    }

    fn edit_tree(&self, name: &str, edit: TreeEdit) -> Result<()> {
        let _guard = self.writes.lock();
        let path = self.resolve(name)?;
        if BASE_DIR.starts_with(&path) {
            return Err(self
                .lang()
                .tr(
                    "Служебный путь недоступен",
                    "Access to this internal path is restricted",
                )
                .into());
        }
        match edit {
            TreeEdit::Folder => fs::create_dir(path),
            TreeEdit::Rename { target } => {
                let target = self.resolve(&target)?;
                if target.try_exists().map_err(error)? {
                    return Err(self
                        .lang()
                        .tr("Имя уже занято", "Name already exists")
                        .into());
                }
                fs::rename(path, target)
            }
            TreeEdit::Delete { folder: true } => fs::remove_dir_all(path),
            TreeEdit::Delete { folder: false } => fs::remove_file(path),
        }
        .map_err(error)
    }

    fn entries(&self) -> impl Iterator<Item = Result<ignore::DirEntry>> {
        WalkBuilder::new(&self.root)
            .hidden(false)
            .parents(false)
            .require_git(false)
            .filter_entry(|e| {
                e.depth() == 0
                    || (!hidden(&e.file_name().to_string_lossy())
                        && !e.path().starts_with(&*BASE_DIR))
            })
            .build()
            .filter_map(|entry| match entry {
                Ok(e)
                    if e.depth() > 0
                        && e.file_type().is_some_and(|t| t.is_file() || t.is_dir()) =>
                {
                    Some(Ok(e))
                }
                Ok(_) => None,
                Err(e) => Some(Err(error(e))),
            })
    }

    fn files(&self) -> impl Iterator<Item = Result<PathBuf>> {
        self.entries()
            .filter(|item| !matches!(item, Ok(e) if e.file_type().is_some_and(|t| t.is_dir())))
            .map(|item| item.map(ignore::DirEntry::into_path))
            .take(MAX_FILES + 1)
    }

    fn read(&self, name: &str, text_only: bool, known_version: Option<&str>) -> Result<Value> {
        self.read_path(self.resolve(name)?, name, text_only, known_version)
    }

    pub fn read_worktree(&self, root: &Path, name: &str) -> Result<Value> {
        if root.canonicalize().map_err(error)? != root {
            return Err(self
                .lang()
                .tr("Рабочая копия недоступна", "Working copy is unavailable")
                .into());
        }
        self.read_path(self.resolve_in(root, name, false)?, name, true, None)
    }

    fn read_path(
        &self,
        path: PathBuf,
        name: &str,
        text_only: bool,
        known_version: Option<&str>,
    ) -> Result<Value> {
        let ext = path
            .extension()
            .unwrap_or_default()
            .to_string_lossy()
            .to_ascii_lowercase();
        let image = matches!(
            ext.as_str(),
            "jpg" | "jpeg" | "webp" | "png" | "gif" | "bmp"
        );
        let doc = matches!(
            ext.as_str(),
            "docx" | "pptx" | "pdf" | "xls" | "xlsx" | "xlsm" | "ipynb"
        );
        if text_only && (doc || image) {
            return Err(self
                .lang()
                .tr(
                    "Предпросмотр доступен только для текста",
                    "Only text files can be previewed",
                )
                .into());
        }
        let limit = if doc || image { MAX_DOCUMENT } else { MAX_TEXT };
        let meta = fs::metadata(&path).map_err(error)?;
        if !meta.is_file() || meta.len() > limit {
            let mib = limit / 1024 / 1024;
            return Err(match self.lang() {
                Language::Russian => format!("Ожидается файл до {mib} МиБ"),
                Language::English => format!("Expected a file up to {mib} MiB"),
            });
        }
        let bytes = fs::read(&path).map_err(error)?;
        let version = hash(&bytes);
        if known_version == Some(version.as_str()) {
            return Ok(Value::Null);
        }
        let (kind, text) = if image {
            let mime = if ext == "jpg" { "jpeg" } else { &ext };
            (
                "image",
                format!("data:image/{mime};base64,{}", STANDARD.encode(bytes)),
            )
        } else if doc {
            let view = read_path(&path, name, 0, 5000, "read", name, 200_000);
            if view.status != "ok" {
                return Err(view.output);
            }
            if hash(&fs::read(path).map_err(error)?) != version {
                return Err(self
                    .lang()
                    .tr(
                        "Материал изменился, откройте его заново",
                        "The artifact changed. Reopen it",
                    )
                    .into());
            }
            ("document", view.output)
        } else {
            if bytes.contains(&0) {
                return Err(self.lang().tr("Двоичный файл", "Binary file").into());
            }
            (
                "text",
                String::from_utf8(bytes)
                    .map_err(|_| self.lang().tr("Файл не в UTF-8", "File is not valid UTF-8"))?,
            )
        };
        Ok(json!({"path":name,"kind":kind,"text":text,"version":version,"size":meta.len()}))
    }

    fn save(&self, name: &str, version: Option<&str>, text: &str) -> Result<String> {
        use std::io::Write;
        let _guard = self.writes.lock();
        let path = self.resolve(name)?;
        if text.len() as u64 > MAX_TEXT {
            return Err(self
                .lang()
                .tr("Файл больше 4 МиБ", "File exceeds 4 MiB")
                .into());
        }
        match version {
            Some(expected) => {
                if fs::metadata(&path).map_err(error)?.len() > MAX_TEXT
                    || hash(&fs::read(&path).map_err(error)?) != expected
                {
                    return Err(self
                        .lang()
                        .tr(
                            "Файл изменился на диске. Сравните версии перед сохранением",
                            "File changed on disk. Compare versions before saving",
                        )
                        .into());
                }
                atomic_write_bytes(&path, text.as_bytes()).map_err(error)?;
            }
            None => {
                fs::create_dir_all(path.parent().unwrap()).map_err(error)?;
                let mut file = fs::File::create_new(&path).map_err(error)?;
                file.write_all(text.as_bytes())
                    .and_then(|_| file.sync_all())
                    .map_err(error)?;
            }
        }
        let actual = fs::read(path).map_err(error)?;
        if actual != text.as_bytes() {
            return Err(self
                .lang()
                .tr(
                    "Файл изменился во время записи",
                    "File changed while saving",
                )
                .into());
        }
        Ok(hash(&actual))
    }

    pub fn capture(&self, keep_text: bool) -> Snapshot {
        let mut entries = BTreeMap::new();
        let mut remaining = if keep_text { 24 * 1024 * 1024 } else { 0 };
        let mut complete = true;
        let mut total = 0;
        for item in self.files() {
            let Ok(path) = item else {
                complete = false;
                continue;
            };
            let Ok(name) = relative(self, &path) else {
                complete = false;
                continue;
            };
            let Ok(meta) = path.metadata() else {
                complete = false;
                continue;
            };
            total += meta.len();
            if entries.len() == MAX_FILES || total > 256 * 1024 * 1024 {
                complete = false;
                break;
            }
            if meta.len() > MAX_DOCUMENT {
                complete = false;
                continue;
            }
            let Ok(bytes) = fs::read(path) else {
                complete = false;
                continue;
            };
            let version = hash(&bytes);
            let text =
                if bytes.len() <= remaining && bytes.len() <= 512 * 1024 && !bytes.contains(&0) {
                    remaining -= bytes.len();
                    String::from_utf8(bytes).ok()
                } else {
                    None
                };
            entries.insert(name, (version, text));
        }
        Snapshot { entries, complete }
    }
}

pub struct Snapshot {
    entries: BTreeMap<String, (String, Option<String>)>,
    pub complete: bool,
}

impl Snapshot {
    pub fn version(&self) -> Option<String> {
        if !self.complete {
            return None;
        }
        let mut digest = digest::Context::new(&SHA256);
        for (name, (version, _)) in &self.entries {
            digest.update(name.as_bytes());
            digest.update(&[0]);
            digest.update(version.as_bytes());
        }
        Some(version_hex(digest.finish()))
    }

    pub fn changes(&self, newer: &Snapshot) -> Vec<Value> {
        let names = self
            .entries
            .keys()
            .chain(newer.entries.keys())
            .collect::<BTreeSet<_>>();
        names
            .into_iter()
            .filter_map(|name| {
                let a = self.entries.get(name);
                let b = newer.entries.get(name);
                if a.map(|v| &v.0) == b.map(|v| &v.0) {
                    return None;
                }
                if a.is_none() && !self.complete || b.is_none() && !newer.complete {
                    return None;
                }
                Some(json!({
                    "path":name,
                    "before":a.and_then(|v|v.1.as_ref()),
                    "after":b.and_then(|v|v.1.as_ref()),
                    "from":a.map(|v|&v.0),
                    "to":b.map(|v|&v.0)
                }))
            })
            .collect()
    }
}

#[tauri::command]
pub fn project(project: Workspace) -> Value {
    json!({"root":project.dir(),"name":project.root.file_name().unwrap_or_default().to_string_lossy(),"trusted":project.trusted.load(Ordering::Acquire)})
}

#[tauri::command]
pub async fn trust(project: Workspace<'_>) -> Result<bool> {
    let lang = project.lang();
    let root = project.dir();
    let description = match lang {
        Language::Russian => format!("Разрешить запуск команд, Git, интеграций и агента в {root}?\n\nКод проекта может выполняться с правами текущего пользователя. Доверие действует только в этом окне."),
        Language::English => format!("Allow commands, Git, integrations and the agent to run in {root}?\n\nProject code may run with your account's permissions. Trust applies only to this window."),
    };
    let confirm = lang.tr("Доверять", "Trust");
    let answer = rfd::AsyncMessageDialog::new()
        .set_title(lang.tr("Доверие к проекту", "Project trust"))
        .set_description(description)
        .set_buttons(rfd::MessageButtons::OkCancelCustom(
            confirm.into(),
            lang.tr("Отмена", "Cancel").into(),
        ))
        .show()
        .await;
    if answer == rfd::MessageDialogResult::Ok
        || matches!(answer, rfd::MessageDialogResult::Custom(ref label) if label == confirm)
    {
        project.trusted.store(true, Ordering::Release);
    }
    Ok(project.trusted.load(Ordering::Acquire))
}

#[tauri::command]
pub async fn choose_folder(project: Workspace<'_>) -> Result<()> {
    if let Some(selected) = rfd::AsyncFileDialog::new()
        .set_title(project.lang().tr("Открыть папку", "Open folder"))
        .pick_folder()
        .await
    {
        let folder = Project::new(selected.path(), project.settings.clone())?;
        std::process::Command::new(std::env::current_exe().map_err(error)?)
            .arg(folder.dir())
            .spawn()
            .map_err(error)?;
    }
    Ok(())
}

#[tauri::command]
pub async fn list_files(project: Workspace<'_>) -> Result<Value> {
    let project = project.inner().clone();
    blocking(move || {
        let mut paths = Vec::new();
        let mut folders = Vec::new();
        let mut skipped = 0;
        let mut truncated = false;
        for item in project.entries() {
            if paths.len() == MAX_FILES || folders.len() == MAX_FILES {
                truncated = true;
                break;
            }
            match item.and_then(|e| Ok((relative(&project, e.path())?, e.file_type()))) {
                Ok((name, Some(kind))) if kind.is_dir() => folders.push(name),
                Ok((name, _)) => paths.push(name),
                Err(_) => skipped += 1,
            }
        }
        paths.sort_unstable();
        folders.sort_unstable();
        Ok(json!({"paths":paths,"folders":folders,"skipped":skipped,"truncated":truncated}))
    })
    .await
}

#[tauri::command]
pub async fn read_file(
    project: Workspace<'_>,
    path: String,
    text_only: Option<bool>,
    known_version: Option<String>,
) -> Result<Value> {
    let project = project.inner().clone();
    blocking(move || {
        project.read(
            &path,
            text_only.unwrap_or_default(),
            known_version.as_deref(),
        )
    })
    .await
}

#[tauri::command]
pub async fn save_file(
    project: Workspace<'_>,
    path: String,
    version: Option<String>,
    text: String,
) -> Result<String> {
    let project = project.inner().clone();
    blocking(move || project.save(&path, version.as_deref(), &text)).await
}

#[tauri::command]
pub async fn edit_tree(project: Workspace<'_>, path: String, edit: TreeEdit) -> Result<()> {
    let project = project.inner().clone();
    blocking(move || project.edit_tree(&path, edit)).await
}

#[tauri::command]
pub async fn save_copy(project: Workspace<'_>, path: String, version: String) -> Result<()> {
    let path = project.resolve(&path)?;
    let lang = project.lang();
    let Some(target) = rfd::AsyncFileDialog::new()
        .set_title(lang.tr("Сохранить копию", "Save a copy"))
        .set_file_name(path.file_name().unwrap_or_default().to_string_lossy())
        .save_file()
        .await
    else {
        return Ok(());
    };
    blocking(move || {
        let data = fs::read(path).map_err(error)?;
        if hash(&data) != version {
            return Err(lang
                .tr("Содержимое уже изменилось", "Contents have already changed")
                .into());
        }
        atomic_write_bytes(target.path(), &data).map_err(error)
    })
    .await
}

#[tauri::command]
pub async fn snapshot(project: Workspace<'_>) -> Result<Option<String>> {
    let project = project.inner().clone();
    blocking(move || Ok(project.capture(false).version())).await
}

#[derive(Serialize)]
struct Hit {
    line: usize,
    start: usize,
    length: usize,
    before: String,
    matched: String,
    after: String,
}

#[derive(Serialize)]
struct SearchFile {
    path: String,
    buffer: bool,
    hits: Vec<Hit>,
}

#[derive(Serialize)]
pub struct SearchResults {
    files: Vec<SearchFile>,
    skipped: usize,
    truncated: bool,
}

fn find_matches(
    project: &Project,
    query: &str,
    sensitive: bool,
    regexp: bool,
    filter: &str,
    buffers: &BTreeMap<String, String>,
) -> Result<SearchResults> {
    if query.is_empty() {
        return Err(project.lang().tr("Пустой запрос", "Empty query").into());
    }
    let pattern = if regexp {
        query.to_owned()
    } else {
        regex::escape(query)
    };
    let pattern = RegexBuilder::new(&pattern)
        .case_insensitive(!sensitive)
        .build()
        .map_err(error)?;
    let filter = filter.trim().replace('\\', "/").to_lowercase();
    let mut result = SearchResults {
        files: Vec::new(),
        skipped: 0,
        truncated: false,
    };
    let mut remaining = 400;
    for (i, item) in project.files().enumerate() {
        if i == MAX_FILES {
            result.truncated = true;
            break;
        }
        let Ok(path) = item else {
            result.skipped += 1;
            continue;
        };
        let name = relative(project, &path)?;
        if !filter.is_empty() && !name.to_lowercase().contains(&filter) {
            continue;
        }
        let opened = buffers.get(&name);
        let disk;
        let text = if let Some(buffer) = opened {
            buffer
        } else {
            if !path.metadata().is_ok_and(|m| m.len() <= MAX_TEXT) {
                result.skipped += 1;
                continue;
            }
            let Ok(contents) = fs::read_to_string(path) else {
                result.skipped += 1;
                continue;
            };
            if contents.contains('\0') {
                result.skipped += 1;
                continue;
            }
            disk = contents;
            &disk
        };
        let mut hits = vec![];
        'lines: for (index, line) in text.lines().enumerate() {
            let (mut last, mut column) = (0, 0);
            for m in pattern.find_iter(line) {
                if remaining == 0 {
                    result.truncated = true;
                    break 'lines;
                }
                column += line[last..m.start()].encode_utf16().count();
                let length = m.as_str().encode_utf16().count();
                let prefix = &line[..m.start()];
                let begin = prefix.char_indices().rev().nth(28).map_or(0, |(i, _)| i);
                hits.push(Hit {
                    line: index + 1,
                    start: column,
                    length,
                    before: prefix[begin..].trim_start().to_owned(),
                    matched: m.as_str().chars().take(125).collect(),
                    after: line[m.end()..].chars().take(80).collect(),
                });
                column += length;
                last = m.end();
                remaining -= 1;
            }
        }
        if !hits.is_empty() {
            result.files.push(SearchFile {
                path: name,
                buffer: opened.is_some(),
                hits,
            });
        }
        if result.truncated {
            break;
        }
    }
    result.files.sort_by(|a, b| a.path.cmp(&b.path));
    Ok(result)
}

#[tauri::command]
pub async fn search(
    project: Workspace<'_>,
    query: String,
    sensitive: bool,
    regexp: bool,
    filter: String,
    buffers: BTreeMap<String, String>,
) -> Result<SearchResults> {
    let project = project.inner().clone();
    blocking(move || find_matches(&project, &query, sensitive, regexp, &filter, &buffers)).await
}

#[tauri::command]
pub async fn repository(
    project: Workspace<'_>,
    action: String,
    path: Option<String>,
    message: Option<String>,
    options: Option<git::RepositoryOptions>,
) -> Result<Value> {
    let project = project.inner().clone();
    blocking(move || {
        git::run(
            &project,
            &action,
            path.as_deref(),
            message.as_deref(),
            options.unwrap_or_default(),
        )
    })
    .await
}
