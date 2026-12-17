//! Git working-tree and commit adapters. Preserve binary NUL-delimited
//! output where Git path quoting must be disabled.
use super::tools::shell_process::{capture, decode_text, exit_code};
use crate::core::{
    models::git::{GitCommit, GitError, GitFile, GitSnapshot, LineStats},
    ports::git::GitRepository as GitPort,
};
use indexmap::IndexMap;
use std::{
    ffi::OsString,
    fs::File,
    io::{self, BufRead, BufReader, Read},
    path::Path,
    process::{Command, Output, Stdio},
    time::Duration,
};
use unicode_casefold::UnicodeCaseFold;
type Result<T> = std::result::Result<T, GitError>;

fn command(args: &[&str], workdir: &str) -> Command {
    let mut cmd = Command::new("git");
    cmd.arg("--no-pager")
        .args(args.iter().map(|s| os_argument(s)))
        .current_dir(workdir)
        .env("GIT_OPTIONAL_LOCKS", "0");
    cmd
}
fn process_error(e: io::Error) -> GitError {
    GitError(format!("Git process failed: {e}"))
}
fn failure(stderr: &[u8], code: i32) -> GitError {
    let detail = String::from_utf8_lossy(stderr);
    if detail.trim().is_empty() {
        GitError(format!("Git command failed with exit code {code}"))
    } else {
        GitError(detail.trim().into())
    }
}
pub fn _run_with(
    args: &[&str],
    workdir: &str,
    ok_codes: &[i32],
    execute: impl FnOnce(&mut Command) -> io::Result<Output>,
) -> Result<Vec<u8>> {
    let result = execute(&mut command(args, workdir)).map_err(process_error)?;
    let code = exit_code(result.status);
    if !ok_codes.contains(&code) {
        return Err(failure(&result.stderr, code));
    }
    Ok(result.stdout)
}
pub fn _run_bytes(args: &[&str], workdir: &str, ok_codes: &[i32]) -> Result<Vec<u8>> {
    _run_with(args, workdir, ok_codes, |cmd| {
        capture(cmd, None, Duration::from_secs(20))
    })
}
pub fn _run(args: &[&str], workdir: &str, ok_codes: &[i32]) -> Result<String> {
    _run_bytes(args, workdir, ok_codes).map(|data| decode_text(&data))
}

// Unicode surrogate codepoints are not legal in a Rust String. Escape just
// the undecodable bytes with a reserved noncharacter, doubling literals of
// the marker, and reverse this transformation at the OS path boundary.
const ESCAPE: char = '\u{fdd0}';
fn _decode(bytes: &[u8]) -> String {
    let mut value = String::new();
    for chunk in bytes.utf8_chunks() {
        for c in chunk.valid().chars() {
            value.push(c);
            if c == ESCAPE {
                value.push(c)
            }
        }
        for &b in chunk.invalid() {
            value.push(ESCAPE);
            value.push(char::from_u32(0xe000 + b as u32).unwrap())
        }
    }
    value
}
fn os_argument(s: &str) -> OsString {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStringExt;
        if s.contains(ESCAPE) {
            let mut raw = Vec::new();
            let mut iter = s.chars().peekable();
            while let Some(c) = iter.next() {
                if c == ESCAPE {
                    match iter.peek().copied() {
                        Some(ESCAPE) => {
                            iter.next();
                        }
                        Some(ch @ '\u{e080}'..='\u{e0ff}') => {
                            raw.push((ch as u32 - 0xe000) as u8);
                            iter.next();
                            continue;
                        }
                        _ => {}
                    }
                }
                raw.extend_from_slice(c.encode_utf8(&mut [0; 4]).as_bytes());
            }
            return OsString::from_vec(raw);
        }
    }
    s.into()
}
pub fn _parse_status(data: &[u8]) -> Vec<(String, String, Option<String>)> {
    let mut fields = data.split(|b| *b == 0).peekable();
    let mut entries = Vec::new();
    while let Some(field) = fields.next() {
        if field.len() < 3 {
            continue;
        }
        let xy = _decode(&field[..2]);
        if xy == "!!" {
            continue;
        }
        let path = _decode(&field[3..]);
        let old = if xy.contains(['R', 'C']) && fields.peek().is_some_and(|s| !s.is_empty()) {
            fields.next().map(_decode)
        } else {
            None
        };
        entries.push((xy, path, old));
    }
    entries
}
pub fn _line_stats(added: i64, deleted: i64) -> LineStats {
    let modified = added.min(deleted);
    LineStats {
        modified,
        added: added - modified,
        deleted: deleted - modified,
    }
}
pub fn _parse_numstat(data: &[u8]) -> IndexMap<String, LineStats> {
    let mut result = IndexMap::<String, LineStats>::new();
    let mut fields = data.split(|b| *b == 0);
    while let Some(field) = fields.next() {
        let mut parts = field.splitn(3, |b| *b == b'\t');
        let Some((a, d)) = parts.next().zip(parts.next()) else {
            continue;
        };
        let Some(path) = parts.next() else { continue };
        let parse = |s: &[u8]| std::str::from_utf8(s).ok()?.trim().parse::<i64>().ok();
        let Some((added, deleted)) = parse(a).zip(parse(d)) else {
            continue;
        };
        let path = if path.is_empty() {
            let Some(dst) = fields.nth(1) else { break };
            dst
        } else {
            path
        };
        *result.entry(_decode(path)).or_default() += _line_stats(added, deleted);
    }
    result
}
fn _diff_stats(workdir: &str, cached: bool) -> Result<IndexMap<String, LineStats>> {
    let mut args = vec!["diff", "--numstat", "-z", "--no-ext-diff"];
    if cached {
        args.push("--cached");
    }
    Ok(_parse_numstat(&_run_bytes(&args, workdir, &[0])?))
}
fn _untracked_lines(root: &str, path: &str) -> Result<i64> {
    let file = Path::new(root).join(os_argument(path));
    if file.is_symlink() {
        return Ok(0);
    }
    (|| -> io::Result<i64> {
        let mut file = File::open(file)?;
        let mut chunk = [0; 64 * 1024];
        let mut lines = 0;
        let mut trailing = false;
        loop {
            let n = file.read(&mut chunk)?;
            if n == 0 {
                break;
            }
            if chunk[..n].contains(&0) {
                return Ok(0);
            }
            lines += chunk[..n].iter().filter(|&&b| b == b'\n').count() as i64;
            trailing = chunk[n - 1] != b'\n';
        }
        Ok(lines + i64::from(trailing))
    })()
    .map_err(|e| GitError(format!("Failed to read untracked file {path}: {e}")))
}

pub fn load_snapshot(workdir: &str) -> Result<GitSnapshot> {
    let root = _run(&["rev-parse", "--show-toplevel"], workdir, &[0])?
        .trim()
        .to_owned();
    let mut branch = _run(&["symbolic-ref", "--short", "-q", "HEAD"], &root, &[0, 1])?
        .trim()
        .to_owned();
    if branch.is_empty() {
        branch = _run(&["rev-parse", "--short", "HEAD"], &root, &[0, 128])?
            .trim()
            .to_owned()
    }
    if branch.is_empty() {
        branch = "HEAD".into()
    }
    let raw = _run_bytes(
        &["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        &root,
        &[0],
    )?;
    let unstaged = _diff_stats(&root, false)?;
    let staged = _diff_stats(&root, true)?;
    let stats = |path: &str| {
        unstaged.get(path).copied().unwrap_or_default()
            + staged.get(path).copied().unwrap_or_default()
    };
    let mut files = Vec::new();
    for (xy, path, old_path) in _parse_status(&raw) {
        let (stats, status) = if xy == "??" {
            (
                LineStats {
                    added: _untracked_lines(&root, &path)?,
                    ..Default::default()
                },
                "?".to_owned(),
            )
        } else {
            let mut values = stats(&path);
            if values == LineStats::default() {
                if let Some(previous) = &old_path {
                    values = stats(previous);
                }
            }
            (
                values,
                xy.chars()
                    .find(|c| !matches!(c, ' ' | '?'))
                    .unwrap_or('M')
                    .to_string(),
            )
        };
        files.push(GitFile {
            path,
            old_path,
            status,
            stats,
        });
    }
    files.sort_by_cached_key(|f| f.path.case_fold().collect::<String>());
    Ok(GitSnapshot {
        root,
        branch,
        files,
    })
}
pub fn file_diff(workdir: &str, file: &GitFile, offset: i64, limit: i64) -> Result<String> {
    let mut commands = if file.status == "?" {
        vec![vec![
            "diff",
            "--no-index",
            "--no-ext-diff",
            "--no-color",
            "--",
            if cfg!(windows) { "nul" } else { "/dev/null" },
            &file.path,
        ]]
    } else {
        let mut paths = vec![file.path.as_str()];
        if let Some(old) = file
            .old_path
            .as_deref()
            .filter(|s| !s.is_empty() && *s != file.path)
        {
            paths.push(old)
        }
        let head = !_run(&["rev-parse", "--verify", "HEAD"], workdir, &[0, 128])?
            .trim()
            .is_empty();
        let mut commands = if head {
            vec![vec!["diff", "--no-ext-diff", "--no-color", "HEAD", "--"]]
        } else {
            vec![
                vec!["diff", "--cached", "--no-ext-diff", "--no-color", "--"],
                vec!["diff", "--no-ext-diff", "--no-color", "--"],
            ]
        };
        for args in &mut commands {
            args.extend(paths.iter().copied());
        }
        commands
    };
    if matches!(
        Path::new(&file.path)
            .extension()
            .and_then(|s| s.to_str())
            .map(str::to_ascii_lowercase)
            .as_deref(),
        Some("html" | "htm" | "vue" | "svelte")
    ) {
        for args in &mut commands {
            args.insert(1, "--unified=2147483647");
        }
    }
    let mut output = String::new();
    let (mut skipped, mut count) = (0, 0);
    for args in commands {
        let mut process = command(&args, workdir)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(process_error)?;
        let mut stdout = BufReader::new(process.stdout.take().unwrap());
        let mut stderr = process.stderr.take().unwrap();
        let errors = std::thread::spawn(move || {
            let mut buf = Vec::new();
            let _ = stderr.read_to_end(&mut buf);
            buf
        });
        let mut line = Vec::new();
        loop {
            line.clear();
            if stdout.read_until(b'\n', &mut line).map_err(process_error)? == 0 {
                break;
            }
            for item in decode_text(&line).split_inclusive('\n') {
                if skipped < offset {
                    skipped += 1;
                    continue;
                }
                output.push_str(item);
                count += 1;
                if count == limit {
                    let _ = process.kill();
                    drop(stdout);
                    let _ = process.wait();
                    let _ = errors.join();
                    return Ok(output);
                }
            }
        }
        let code = exit_code(process.wait().map_err(process_error)?);
        let stderr = errors.join().unwrap_or_default();
        if !matches!(code, 0 | 1) {
            return Err(failure(&stderr, code));
        }
    }
    Ok(output)
}
pub fn list_commits(workdir: &str, limit: i64) -> Result<Vec<GitCommit>> {
    let output = _run(
        &[
            "log",
            &format!("--max-count={}", limit.clamp(1, 1000)),
            "--date=short",
            "--format=%H%x1f%h%x1f%ad%x1f%s%x1f%an%x1e",
        ],
        workdir,
        &[0, 128],
    )?;
    Ok(output
        .split('\x1e')
        .filter_map(|record| {
            let mut fields = record.trim().splitn(5, '\x1f');
            Some(GitCommit {
                sha: fields.next()?.into(),
                short_sha: fields.next()?.into(),
                date: fields.next()?.into(),
                subject: fields.next()?.into(),
                author: fields.next()?.into(),
            })
        })
        .collect())
}
pub fn commit_changes(
    workdir: &str,
    sha: &str,
) -> Result<(Vec<GitFile>, IndexMap<String, String>)> {
    let sha = sha.trim();
    if sha.is_empty() {
        return Err(GitError("No commit selected".into()));
    }
    let raw = _run(
        &[
            "show",
            "--format=",
            "--name-status",
            "-M",
            "--no-color",
            sha,
        ],
        workdir,
        &[0],
    )?;
    let stats = _parse_numstat(&_run_bytes(
        &[
            "show",
            "--format=",
            "--numstat",
            "-M",
            "--no-color",
            "-z",
            sha,
        ],
        workdir,
        &[0],
    )?);
    let mut files = Vec::new();
    for line in raw.lines().filter(|s| !s.trim().is_empty()) {
        let parts = line.split('\t').collect::<Vec<_>>();
        let Some(status) = parts[0].chars().next() else {
            continue;
        };
        let (old_path, path) = if matches!(status, 'R' | 'C') && parts.len() >= 3 {
            (Some(parts[1].to_owned()), parts[2])
        } else {
            (None, *parts.last().unwrap())
        };
        let status = if status == 'T' {
            "M".into()
        } else {
            status.to_string()
        };
        files.push(GitFile {
            path: path.to_owned(),
            old_path,
            status,
            stats: stats.get(path).copied().unwrap_or_default(),
        });
    }
    let mut diffs = IndexMap::new();
    for file in &files {
        let mut args = vec![
            "show",
            "--format=",
            "--no-ext-diff",
            "--no-color",
            "-M",
            sha,
            "--",
        ];
        if let Some(old) = file.old_path.as_deref().filter(|s| !s.is_empty()) {
            args.push(old)
        }
        args.push(&file.path);
        diffs.insert(file.path.clone(), _run(&args, workdir, &[0])?);
    }
    Ok((files, diffs))
}
pub fn _pathspecs(files: &[GitFile]) -> Vec<&str> {
    let mut paths = Vec::new();
    for file in files {
        for path in [Some(file.path.as_str()), file.old_path.as_deref()]
            .into_iter()
            .flatten()
        {
            if !path.is_empty() && !paths.contains(&path) {
                paths.push(path)
            }
        }
    }
    paths
}
pub fn commit_files(workdir: &str, files: &[GitFile], message: &str) -> Result<String> {
    let message = message.trim();
    if message.is_empty() {
        return Err(GitError("Commit message is empty".into()));
    }
    let paths = _pathspecs(files);
    if paths.is_empty() {
        return Err(GitError("No files selected".into()));
    }
    let mut untracked = vec!["add", "--"];
    untracked.extend(
        files
            .iter()
            .filter(|f| f.status == "?")
            .map(|f| f.path.as_str()),
    );
    if untracked.len() > 2 {
        _run(&untracked, workdir, &[0])?;
    }
    let mut args = vec!["commit", "--only", "-m", message, "--"];
    args.extend(paths);
    _run(&args, workdir, &[0])?;
    Ok(_run(&["rev-parse", "--short", "HEAD"], workdir, &[0])?
        .trim()
        .into())
}
pub fn stash_files(workdir: &str, files: &[GitFile]) -> Result<String> {
    let paths = _pathspecs(files);
    if paths.is_empty() {
        return Err(GitError("No files selected".into()));
    }
    if files
        .iter()
        .any(|f| f.old_path.as_ref().is_some_and(|s| !s.is_empty()))
    {
        let mut args = vec!["reset", "-q", "HEAD", "--"];
        args.extend(paths.iter().copied());
        _run(&args, workdir, &[0])?;
    }
    let mut args = vec!["stash", "push", "-u", "--"];
    args.extend(paths);
    Ok(_run(&args, workdir, &[0])?.trim().into())
}
pub fn reset_to_commit(workdir: &str, sha: &str, mode: &str) -> Result<String> {
    let sha = sha.trim();
    if sha.is_empty() {
        return Err(GitError("No commit selected".into()));
    }
    if !matches!(mode, "mixed" | "hard") {
        return Err(GitError(format!("Unknown reset mode: {mode}")));
    }
    _run(&["reset", &format!("--{mode}"), sha], workdir, &[0])?;
    Ok(_run(&["rev-parse", "--short", "HEAD"], workdir, &[0])?
        .trim()
        .into())
}
#[derive(Clone, Copy, Debug, Default)]
pub struct GitRepository;
impl GitPort for GitRepository {
    fn load_snapshot(&self, workdir: &str) -> Result<GitSnapshot> {
        load_snapshot(workdir)
    }
    fn file_diff(&self, workdir: &str, file: &GitFile, offset: i64, limit: i64) -> Result<String> {
        file_diff(workdir, file, offset, limit)
    }
    fn list_commits(&self, workdir: &str, limit: i64) -> Result<Vec<GitCommit>> {
        list_commits(workdir, limit)
    }
    fn commit_changes(
        &self,
        workdir: &str,
        sha: &str,
    ) -> Result<(Vec<GitFile>, IndexMap<String, String>)> {
        commit_changes(workdir, sha)
    }
    fn commit_files(&self, workdir: &str, files: &[GitFile], message: &str) -> Result<String> {
        commit_files(workdir, files, message)
    }
    fn stash_files(&self, workdir: &str, files: &[GitFile]) -> Result<String> {
        stash_files(workdir, files)
    }
    fn reset_to_commit(&self, workdir: &str, sha: &str, mode: &str) -> Result<String> {
        reset_to_commit(workdir, sha, mode)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parse_binary_renames_and_stats() {
        assert_eq!(
            _parse_status(b"!! ignored\0R  new\0old\0?? cafe\0"),
            vec![
                ("R ".into(), "new".into(), Some("old".into())),
                ("??".into(), "cafe".into(), None)
            ]
        );
        let stats = _parse_numstat(b"3\t1\t\0old\0new\0-\t-\tbin\x001\t3\tnew\0");
        assert_eq!(
            stats["new"],
            LineStats {
                added: 2,
                deleted: 2,
                modified: 2
            }
        );
        assert!(!stats.contains_key("bin"));
    }
    #[cfg(unix)]
    #[test]
    fn byte_names_roundtrip() {
        use std::os::unix::ffi::OsStrExt;
        let bytes = b"invalid-\x80-\xfe-\xef\xb7\x90.txt";
        assert_eq!(os_argument(&_decode(bytes)).as_bytes(), bytes);
    }
    #[test]
    fn untracked_text_and_binary() -> Result<()> {
        let d = tempfile::tempdir().unwrap();
        let dir = d.path().to_str().unwrap();
        _run(&["init", "-q"], dir, &[0])?;
        std::fs::write(d.path().join("b.txt"), "start\nend").unwrap();
        std::fs::write(d.path().join("A.bin"), b"start\0end").unwrap();
        let snapshot = load_snapshot(dir)?;
        assert_eq!(snapshot.files.len(), 2);
        assert_eq!(snapshot.files[0].path, "A.bin");
        assert_eq!(snapshot.total().added, 2);
        let diff = file_diff(dir, &snapshot.files[1], 1, 2)?;
        assert_eq!(diff.lines().count(), 2);
        Ok(())
    }
}
