use super::{error, Project, Result};
use necli_core::models::git::GitFile;
use necli_infra::git;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    io::{self, BufRead, BufReader, Read},
    path::Path,
    process::{Output, Stdio},
    sync::mpsc,
    thread,
    time::{Duration, Instant},
};

const PAGE_LINES: usize = 300;
const DIFF_FLAGS: &[&str] = &["--patch", "--no-ext-diff", "--no-textconv", "--no-color"];

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct RepositoryOptions {
    pub(super) sha: Option<String>,
    pub(super) offset: Option<usize>,
    pub(super) paths: Vec<String>,
    pub(super) unsaved: Vec<String>,
    pub(super) mode: Option<String>,
    pub(super) confirmed: bool,
}

fn text(root: &str, args: &[&str]) -> Result<String> {
    git::_run(args, root, &[0]).map_err(error)
}

struct DiffPage {
    offset: Option<usize>,
    skip: usize,
    remaining: usize,
    text: String,
}

impl DiffPage {
    fn new(offset: Option<usize>) -> Self {
        Self {
            offset,
            skip: offset.unwrap_or_default(),
            remaining: offset.map_or(5000, |_| PAGE_LINES + 1),
            text: String::new(),
        }
    }

    fn read(
        &mut self,
        project: &Project,
        args: &[&str],
        paths: &[&str],
        codes: &[i32],
    ) -> Result<()> {
        if self.remaining == 0 {
            return Ok(());
        }
        let mut args = args.to_vec();
        args.extend_from_slice(DIFF_FLAGS);
        args.push("--");
        args.extend_from_slice(paths);
        let mut skip = self.skip;
        let mut remaining = self.remaining;
        let output = git::_run_with(&args, project.dir(), codes, |cmd| {
            let mut child = cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
            let mut stdout = BufReader::new(child.stdout.take().unwrap());
            let mut stderr = child.stderr.take().unwrap();
            let (out_tx, out_rx) = mpsc::channel();
            let (err_tx, err_rx) = mpsc::channel();
            let paged = self.offset.is_some();
            thread::spawn(move || {
                let mut selected = Vec::new();
                let mut line = Vec::new();
                let read = (|| -> io::Result<_> {
                    while remaining > 0 {
                        line.clear();
                        if stdout.read_until(b'\n', &mut line)? == 0 {
                            break;
                        }
                        if skip > 0 {
                            skip -= 1;
                        } else {
                            remaining -= 1;
                            if remaining > 0 || !paged {
                                selected.extend_from_slice(&line);
                            }
                        }
                    }
                    io::copy(&mut stdout, &mut io::sink())?;
                    Ok((selected, skip, remaining))
                })();
                let _ = out_tx.send(read);
            });
            thread::spawn(move || {
                let mut errors = Vec::new();
                let read = stderr.read_to_end(&mut errors).map(|_| errors);
                let _ = err_tx.send(read);
            });
            let deadline = Instant::now() + Duration::from_secs(20);
            let wait = || deadline.saturating_duration_since(Instant::now());
            let timeout = || {
                io::Error::new(
                    io::ErrorKind::TimedOut,
                    project
                        .lang()
                        .tr("Время ожидания Git diff истекло", "Git diff timed out"),
                )
            };
            let result = (|| {
                let (stdout, new_skip, new_remaining) =
                    out_rx.recv_timeout(wait()).map_err(|_| timeout())??;
                let stderr = err_rx.recv_timeout(wait()).map_err(|_| timeout())??;
                let status = loop {
                    if let Some(status) = child.try_wait()? {
                        break status;
                    }
                    if wait().is_zero() {
                        return Err(timeout());
                    }
                    thread::sleep(wait().min(Duration::from_millis(5)));
                };
                skip = new_skip;
                remaining = new_remaining;
                Ok(Output {
                    status,
                    stdout,
                    stderr,
                })
            })();
            if result.is_err() {
                let _ = child.kill();
                let _ = child.wait();
            }
            result
        })
        .map_err(error)?;
        self.skip = skip;
        self.remaining = remaining;
        self.text
            .push_str(&String::from_utf8_lossy(&output).replace("\r\n", "\n"));
        Ok(())
    }

    fn value(self) -> Value {
        if let Some(offset) = self.offset {
            let next = if self.remaining == 0 {
                offset.checked_add(PAGE_LINES)
            } else {
                None
            };
            json!({"text":self.text,"next":next})
        } else {
            Value::String(self.text)
        }
    }
}

fn paths_from_git(root: &str, args: &[&str]) -> Result<BTreeSet<String>> {
    let data = git::_run_bytes(args, root, &[0]).map_err(error)?;
    Ok(std::str::from_utf8(&data)
        .map_err(error)?
        .split_terminator('\0')
        .map(str::to_owned)
        .collect())
}

pub(super) fn staged_files(root: &str) -> Result<BTreeSet<String>> {
    paths_from_git(
        root,
        &["diff", "--cached", "--name-only", "--no-ext-diff", "-z"],
    )
}

fn commit_sha<'a>(project: &Project, sha: Option<&'a str>) -> Result<&'a str> {
    let sha = sha
        .filter(|s| matches!(s.len(), 40 | 64) && s.bytes().all(|b| b.is_ascii_hexdigit()))
        .ok_or_else(|| {
            project
                .lang()
                .tr("Укажите полный SHA коммита", "Enter the full commit SHA")
        })?;
    let rev = format!("{sha}^{{commit}}");
    let id = text(
        project.dir(),
        &["rev-parse", "--verify", "--end-of-options", &rev],
    )?;
    if !id.trim().eq_ignore_ascii_case(sha) {
        return Err(project
            .lang()
            .tr(
                "Указанный SHA не является коммитом",
                "The specified SHA is not a commit",
            )
            .into());
    }
    Ok(sha)
}

fn check_path(project: &Project, path: &str) -> Result<()> {
    if path.contains('\u{fdd0}') {
        return Err(project
            .lang()
            .tr(
                "Путь Git не поддерживается редактором",
                "The editor does not support this Git path",
            )
            .into());
    }
    project.resolve(path).map(|_| ())
}

fn stash(project: &Project, changed: &[GitFile], options: &RepositoryOptions) -> Result<String> {
    if options.paths.is_empty() {
        return Err(project
            .lang()
            .tr("Выберите изменения для stash", "Select changes to stash")
            .into());
    }
    let mut files = Vec::new();
    for path in options.paths.iter().collect::<BTreeSet<_>>() {
        let mut file = changed
            .iter()
            .find(|f| &f.path == path)
            .ok_or_else(|| {
                project.lang().tr(
                    "Выбранное изменение больше недоступно",
                    "The selected change is no longer available",
                )
            })?
            .clone();
        if !file.status.contains('R') {
            file.old_path = None;
        }
        files.push(file);
    }
    let paths = git::_pathspecs(&files);
    for path in &paths {
        check_path(project, path)?;
        if project.root.join(path).is_dir() {
            return Err(project
                .lang()
                .tr(
                    "Выбирайте изменённые файлы, а не пути вложенных репозиториев",
                    "Select changed files, not nested repository paths",
                )
                .into());
        }
    }
    if options
        .unsaved
        .iter()
        .any(|path| paths.contains(&path.as_str()))
    {
        return Err(project
            .lang()
            .tr(
                "Сохраните выбранные буферы перед stash",
                "Save the selected buffers before stashing",
            )
            .into());
    }
    let mut args = vec![
        "--literal-pathspecs",
        "stash",
        "push",
        "--include-untracked",
        "--",
    ];
    args.extend(paths);
    text(project.dir(), &args)
}

fn reset(project: &Project, options: &RepositoryOptions) -> Result<String> {
    let root = project.dir();
    let sha = commit_sha(project, options.sha.as_deref())?;
    let mode = options
        .mode
        .as_deref()
        .filter(|m| matches!(*m, "mixed" | "hard"))
        .ok_or_else(|| {
            project.lang().tr(
                "Выберите mixed или hard reset",
                "Choose a mixed or hard reset",
            )
        })?;
    if mode == "hard" {
        if !options.unsaved.is_empty() {
            return Err(project
                .lang()
                .tr(
                    "Сохраните буферы перед hard reset",
                    "Save your buffers before a hard reset",
                )
                .into());
        }
        for args in [
            vec![
                "diff",
                "--cached",
                "--name-only",
                "--no-ext-diff",
                "--no-renames",
                "-z",
                sha,
                "--",
            ],
            vec![
                "diff",
                "--name-only",
                "--no-ext-diff",
                "--no-renames",
                "-z",
                "--",
            ],
        ] {
            for path in paths_from_git(root, &args)? {
                check_path(project, &path)?;
                if project.root.join(&path).is_dir() {
                    return Err(project
                        .lang()
                        .tr(
                            "Hard reset может заменить существующую папку",
                            "A hard reset may replace an existing folder",
                        )
                        .into());
                }
            }
        }
    }
    git::reset_to_commit(root, sha, mode).map_err(error)
}

fn file_patch(
    project: &Project,
    file: &GitFile,
    paths: &[&str],
    staged: bool,
    offset: Option<usize>,
) -> Result<Value> {
    let root = project.dir();
    let mut page = DiffPage::new(offset);
    let mut args = vec!["--literal-pathspecs", "diff"];
    if !staged
        && matches!(
            Path::new(&file.path)
                .extension()
                .and_then(|s| s.to_str())
                .map(str::to_ascii_lowercase)
                .as_deref(),
            Some("html" | "htm" | "vue" | "svelte")
        )
    {
        args.push("--unified=2147483647");
    }
    if staged {
        args.push("--cached");
        page.read(project, &args, paths, &[0])?;
    } else if file.status == "?" {
        if project.root.join(&file.path).is_dir() {
            return Err(project
                .lang()
                .tr(
                    "Нет diff для неотслеживаемой папки",
                    "No diff available for an untracked folder",
                )
                .into());
        }
        args.push("--no-index");
        let null = if cfg!(windows) { "nul" } else { "/dev/null" };
        page.read(project, &args, &[null, &file.path], &[0, 1])?;
    } else if !git::_run(&["rev-parse", "--verify", "HEAD"], root, &[0, 128])
        .map_err(error)?
        .trim()
        .is_empty()
    {
        args.push("HEAD");
        page.read(project, &args, paths, &[0])?;
    } else {
        args.push("--cached");
        page.read(project, &args, paths, &[0])?;
        args.pop();
        page.read(project, &args, paths, &[0])?;
    }
    Ok(page.value())
}

pub(super) fn run(
    project: &Project,
    action: &str,
    path: Option<&str>,
    message: Option<&str>,
    options: RepositoryOptions,
) -> Result<Value> {
    project.require_trust()?;
    if matches!(action, "stash" | "reset") && !options.confirmed {
        return Err(project
            .lang()
            .tr("Подтвердите операцию Git", "Confirm the Git operation")
            .into());
    }
    let _guard = matches!(action, "stash" | "reset" | "commit" | "stage" | "unstage")
        .then(|| project.writes.lock());
    let root = project.dir();
    let top = text(root, &["rev-parse", "--show-toplevel"])?;
    if Path::new(top.trim_end_matches('\n'))
        .canonicalize()
        .map_err(error)?
        != project.root
    {
        return Err(project
            .lang()
            .tr(
                "Откройте корень репозитория Git",
                "Open the Git repository root",
            )
            .into());
    }
    match action {
        "history" => return Ok(json!(git::list_commits(root, 100).map_err(error)?)),
        "commit-diff" => {
            let sha = commit_sha(project, options.sha.as_deref())?;
            let mut page = DiffPage::new(Some(options.offset.unwrap_or_default()));
            page.read(
                project,
                &[
                    "show",
                    "--format=",
                    "--root",
                    "--diff-merges=first-parent",
                    sha,
                ],
                &[],
                &[0],
            )?;
            return Ok(page.value());
        }
        "reset" => return reset(project, &options).map(Value::String),
        "commit" => {
            let msg = message
                .map(str::trim)
                .filter(|m| !m.is_empty())
                .ok_or_else(|| {
                    project
                        .lang()
                        .tr("Введите сообщение коммита", "Enter a commit message")
                })?;
            return text(root, &["commit", "-m", msg]).map(Value::String);
        }
        "status" | "stash" | "stage" | "unstage" | "diff" | "staged" => {}
        _ => {
            return Err(project
                .lang()
                .tr("Неизвестная операция Git", "Unknown Git operation")
                .into())
        }
    }
    if action == "status" {
        let repo = git::load_snapshot(root).map_err(error)?;
        let staged = staged_files(root)?;
        return Ok(json!({"branch":repo.branch,"files":repo.files,"staged":staged}));
    }
    let data = git::_run_bytes(
        &["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        root,
        &[0],
    )
    .map_err(error)?;
    let changed: Vec<_> = git::_parse_status(&data)
        .into_iter()
        .map(|(xy, path, old_path)| GitFile {
            path,
            old_path,
            status: if xy == "??" { "?".into() } else { xy },
            ..GitFile::default()
        })
        .collect();
    if action == "stash" {
        return stash(project, &changed, &options).map(Value::String);
    }
    let file = changed
        .iter()
        .find(|f| Some(f.path.as_str()) == path)
        .ok_or_else(|| {
            project.lang().tr(
                "Изменение больше недоступно",
                "Change is no longer available",
            )
        })?;
    let paths = git::_pathspecs(std::slice::from_ref(file));
    for path in &paths {
        check_path(project, path)?;
    }
    match action {
        "diff" | "staged" => file_patch(project, file, &paths, action == "staged", options.offset),
        "stage" => text(root, &["--literal-pathspecs", "add", "--", &file.path]).map(Value::String),
        "unstage" => {
            let mut args = vec!["--literal-pathspecs", "reset", "--"];
            args.extend(paths);
            text(root, &args).map(Value::String)
        }
        _ => unreachable!(),
    }
}
