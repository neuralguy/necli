//! Git-backed lease provisioning, dependency integration and checkpoint lifecycle.
use super::ranges::git_changed_ranges;
use crate::{
    core::{
        models::workspace::{
            MergeConflict, WorkspaceHandoff, WorkspaceLease, WorkspaceOutcome, WorkspaceRequest,
        },
        ports::workspace::WorkspaceProvisioner,
    },
    infrastructure::tools::shell_process::{capture, decode_text, exit_code},
};
use indexmap::IndexMap;
use parking_lot::RwLock;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashMap},
    fs, io,
    path::{Path, PathBuf},
    process::Command,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

const RUNTIME_LINK_NAMES: [&str; 3] = [".venv", "venv", "node_modules"];
const RUNTIME_LINK_MARKER: &str = ".necli_symlinks";
const SUBAGENT_INDEX_OFFSET: i64 = 1;
const MERGE_HEAD: [&str; 4] = ["rev-parse", "-q", "--verify", "MERGE_HEAD"];
type Result<T> = std::result::Result<T, String>;
type GitOutput = (i32, String, String);

#[derive(Default)]
pub struct GitWorktreeProvisioner {
    pub scratch_root: Option<PathBuf>,
    project_roots: RwLock<HashMap<String, PathBuf>>,
}

fn err(e: io::Error) -> String {
    e.to_string()
}
fn resolve(path: &Path) -> Result<PathBuf> {
    // Canonicalize the existing prefix, even if the last directory is missing.
    if let Ok(p) = path.canonicalize() {
        return Ok(p);
    }
    if let (Some(parent), Some(name)) = (path.parent(), path.file_name()) {
        return Ok(resolve(parent)?.join(name));
    }
    std::path::absolute(path).map_err(err)
}
fn detail<'a>(first: &'a str, fallback: &'a str) -> &'a str {
    if first.is_empty() {
        fallback
    } else {
        first
    }
}

impl GitWorktreeProvisioner {
    pub fn new(scratch_root: Option<PathBuf>) -> Self {
        Self {
            scratch_root,
            ..Default::default()
        }
    }
    fn _handoff_ref(root: &Path) -> Result<String> {
        let (code, mut branch, _) = run(root, &["symbolic-ref", "--quiet", "HEAD"])?;
        if code != 0 || branch.is_empty() {
            let (code, sha, error) = run(root, &["rev-parse", "--verify", "HEAD"])?;
            if code != 0 {
                return Err(format!("Cannot identify checkout revision: {error}"));
            }
            branch = format!("detached:{sha}");
        }
        let key = format!(
            "{:x}",
            Sha256::digest(format!("{}:{branch}", resolve(root)?.display()).as_bytes())
        );
        Ok(format!("refs/necli/subagents/handoff/{}", &key[..24]))
    }
    fn _run_root(&self, lease: &WorkspaceLease) -> Result<PathBuf> {
        self.project_roots
            .read()
            .get(&lease.run_id)
            .cloned()
            .ok_or_else(|| format!("Unknown run identifier: {}", lease.run_id))
    }
    fn _ensure_git_repo(&self, root: &Path) -> Result<String> {
        if !_git_available() {
            return Err("Git executable was not found".into());
        }
        if !root.is_dir() {
            return Err(format!(
                "Working directory does not exist: {}",
                root.display()
            ));
        }
        if !root.join(".git").exists() && !_is_git_repo(root)? {
            log::info!("Initializing Git repository at {}", root.display());
            checked(root, &["init"])?;
            _ensure_git_identity(root)?;
        }
        if let Some(head) = _get_head_sha(root)? {
            return Ok(head);
        }
        log::info!("Creating initial Git commit for isolated worktrees");
        run(root, &["add", "-A"])?;
        checked(
            root,
            &[
                "commit",
                "--allow-empty",
                "-m",
                "Initial commit for subagents",
            ],
        )?;
        _get_head_sha(root)?.ok_or_else(|| "Failed to create initial Git commit".into())
    }
    pub fn _create_worktree(
        &self,
        root: &Path,
        index: i64,
        run_id: &str,
        base_sha: &str,
    ) -> Result<WorkspaceLease> {
        self._create_worktree_with(root, index, run_id, base_sha, _setup_symlinks)
    }
    /// Keep setup injectable for rollback/failure tests, like the original module-level helper.
    #[doc(hidden)]
    pub fn _create_worktree_with(
        &self,
        root: &Path,
        index: i64,
        run_id: &str,
        base_sha: &str,
        setup: impl FnOnce(&Path, &Path) -> Result<()>,
    ) -> Result<WorkspaceLease> {
        let scratch = match &self.scratch_root {
            Some(p) => p.clone(),
            None => {
                let directory = checked(root, &["rev-parse", "--git-common-dir"])?;
                resolve(&root.join(directory))?.join("subagents")
            }
        };
        let number = index + SUBAGENT_INDEX_OFFSET;
        let path = scratch.join(run_id).join(format!("sub-{number}"));
        fs::create_dir_all(path.parent().unwrap()).map_err(err)?;
        if path.exists() {
            return Err(format!("Subagent worktree already exists: {}. Recover its files before reusing this run identifier.",path.display()));
        }
        let branch = format!("subagent/{run_id}-{number}");
        if run(
            root,
            &["show-ref", "--verify", &format!("refs/heads/{branch}")],
        )?
        .0 == 0
        {
            return Err(format!("Subagent branch already exists: {branch}. Use a different run identifier; existing commits are preserved."));
        }
        checked(
            root,
            &[
                "worktree",
                "add",
                "-b",
                &branch,
                &path.to_string_lossy(),
                base_sha,
            ],
        )?;
        let lease = WorkspaceLease {
            path,
            branch,
            run_id: run_id.into(),
            index,
            base_sha: base_sha.into(),
            ..Default::default()
        };
        if let Err(setup_error) = setup(&lease.path, root) {
            let mut rollback_errors = vec![];
            if let Err(e) = self._cleanup_worktree(root, &lease) {
                rollback_errors.push(format!("worktree cleanup failed: {e}"));
            }
            if !lease.path.exists() {
                let (code, _, error) = run(root, &["branch", "-D", &lease.branch])?;
                if code != 0 {
                    rollback_errors.push(format!(
                        "branch cleanup failed: {}",
                        detail(&error, &lease.branch)
                    ))
                }
            } else {
                rollback_errors.push(format!("worktree remains at {}", lease.path.display()));
            }
            let mut message = format!("Worktree setup failed for {}: {setup_error}", lease.branch);
            if !rollback_errors.is_empty() {
                message.push_str("; rollback incomplete: ");
                message.push_str(&rollback_errors.join("; "));
            }
            return Err(message);
        }
        log::info!(
            "Created worktree for subagent {number}: {} on {} from {:.8}",
            lease.path.display(),
            lease.branch,
            base_sha
        );
        Ok(lease)
    }
    fn _commit_worktree(&self, lease: &WorkspaceLease, prompt: &str) -> Result<()> {
        let path = &lease.path;
        checked(path, &["add", "-A", "-f"])?;
        _remove_runtime_links_from_index(path, None)?;
        let (code, output, error) = run(path, &["diff", "--cached", "--name-only"])?;
        if code != 0 {
            return Err(format!(
                "Failed to list staged changes with exit code {code}: {}",
                detail(&error, &output)
            ));
        }
        if output.is_empty() {
            log::info!(
                "Subagent {} has no changes on {}",
                lease.index + SUBAGENT_INDEX_OFFSET,
                lease.branch
            );
            return Ok(());
        }
        checked(path, &["commit", "-m", &_commit_message(prompt)])?;
        Ok(())
    }
    fn _summarize_committed(&self, lease: &WorkspaceLease) -> Result<WorkspaceOutcome> {
        let path = &lease.path;
        let commit_sha = _get_head_sha(path)?.unwrap_or_default();
        let range = format!("{}..HEAD", lease.base_sha);
        let commits_count = optional(path, &["rev-list", "--count", &range], None)?
            .parse()
            .unwrap_or_default();
        let files_changed = _split_lines(&optional(path, &["diff", "--name-only", &range], None)?);
        let diff_stat = optional(path, &["diff", "--stat", &range], None)?;
        Ok(WorkspaceOutcome {
            commit_sha,
            commits_count,
            has_changes: !files_changed.is_empty(),
            files_changed,
            diff_stat,
        })
    }
    fn _summarize_uncommitted(&self, lease: &WorkspaceLease) -> Result<WorkspaceOutcome> {
        let path = &lease.path;
        let commit_sha = _get_head_sha(path)?.unwrap_or_default();
        // Keep the alternate Git index disposable without touching the actual staging area.
        let temp = tempfile::Builder::new()
            .prefix("subagent-index-")
            .tempdir()
            .map_err(err)?;
        let index = temp.path().join("index");
        let index = Some(index.as_path());
        if _run_git(path, &["read-tree", "HEAD"], false, index)?.0 != 0 {
            return Ok(WorkspaceOutcome {
                commit_sha,
                ..Default::default()
            });
        }
        _run_git(path, &["add", "-A", "-f"], false, index)?;
        _remove_runtime_links_from_index(path, index)?;
        let files_changed = _split_lines(&optional(
            path,
            &["diff", "--cached", "--name-only"],
            index,
        )?);
        let diff_stat = optional(path, &["diff", "--cached", "--stat"], index)?;
        Ok(WorkspaceOutcome {
            commit_sha,
            has_changes: !files_changed.is_empty(),
            files_changed,
            diff_stat,
            ..Default::default()
        })
    }
    pub fn _cleanup_worktree(&self, root: &Path, lease: &WorkspaceLease) -> Result<()> {
        run(
            root,
            &[
                "worktree",
                "remove",
                "--force",
                &lease.path.to_string_lossy(),
            ],
        )?;
        if lease.path.exists() {
            #[cfg(windows)]
            _remove_windows_junctions(&lease.path)?;
            fs::remove_dir_all(&lease.path).map_err(err)?;
        }
        if let Some(parent) = lease.path.parent() {
            if parent.is_dir() && fs::read_dir(parent).map_err(err)?.next().is_none() {
                fs::remove_dir(parent).map_err(err)?;
            }
        }
        Ok(())
    }
    pub fn _cleanup_stale_branches(
        &self,
        root: &Path,
        current_run_id: Option<&str>,
    ) -> Result<usize> {
        if !_is_git_repo(root)? {
            return Ok(0);
        }
        let current = optional(root, &["rev-parse", "--abbrev-ref", "HEAD"], None)?;
        let output = optional(
            root,
            &[
                "for-each-ref",
                "--format=%(refname:short) %(committerdate:unix)",
                "refs/heads/subagent/",
            ],
            None,
        )?;
        let marker = current_run_id
            .filter(|id| !id.is_empty())
            .map(|id| format!("subagent/{id}-"));
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        let mut removed = 0;
        for line in output.lines() {
            let Some((branch, timestamp)) = line
                .trim()
                .rsplit_once(' ')
                .and_then(|(b, t)| Some((b, t.parse::<u64>().ok()?)))
                .filter(|(b, _)| !b.is_empty())
            else {
                log::warn!("Skipping malformed subagent branch reference: {line}");
                continue;
            };
            if branch == current {
                log::info!("Skipping active subagent branch {branch}");
                continue;
            }
            if marker.as_ref().is_some_and(|s| branch.starts_with(s)) {
                log::info!("Skipping current-run subagent branch {branch}");
                continue;
            }
            if now - (timestamp as f64) < 7200.0 {
                log::info!("Keeping recent subagent branch {branch}");
                continue;
            }
            let (code, _, error) = run(root, &["branch", "-d", branch])?;
            if code == 0 {
                removed += 1
            } else {
                log::warn!("Failed to delete subagent branch {branch}: {error}")
            }
        }
        if removed > 0 {
            log::info!("Removed {removed} stale subagent branches")
        }
        Ok(removed)
    }
    /// Inject worktree and cleanup operations to exercise fault boundaries.
    #[doc(hidden)]
    pub fn _prepare_with(
        &self,
        working_directory: &Path,
        run_id: &str,
        count: i64,
        base_sha: Option<&str>,
        mut create: impl FnMut(&Path, i64, &str, &str) -> Result<WorkspaceLease>,
        mut cleanup: impl FnMut(&Path, &WorkspaceLease) -> Result<()>,
    ) -> Result<Vec<WorkspaceLease>> {
        if count <= 0 {
            return Ok(vec![]);
        }
        let root = resolve(working_directory)?;
        self.project_roots
            .write()
            .insert(run_id.into(), root.clone());
        let checkout = self
            ._ensure_git_repo(&root)
            .map_err(|e| format!("Git setup failed: {e}"))?;
        let base = base_sha.filter(|s| !s.is_empty()).unwrap_or(&checkout);
        let (code, _, error) = run(&root, &["cat-file", "-e", &format!("{base}^{{commit}}")])?;
        if code != 0 {
            return Err(format!("Unknown swarm execution base: {error}"));
        }
        self._cleanup_stale_branches(&root, Some(run_id))?;
        let mut leases = vec![];
        for index in 0..count {
            match create(&root, index, run_id, base) {
                Ok(lease) => leases.push(lease),
                Err(e) => {
                    for lease in &leases {
                        if let Err(cleanup_error) = cleanup(&root, lease) {
                            log::warn!(
                                "workspace: rollback cleanup failed for {}: {cleanup_error}",
                                lease.branch
                            );
                        }
                    }
                    return Err(format!("Worktree setup failed: {e}"));
                }
            }
        }
        Ok(leases)
    }
}

impl WorkspaceProvisioner for GitWorktreeProvisioner {
    fn acquire(&self, request: WorkspaceRequest) -> Result<WorkspaceLease> {
        let root = resolve(&request.working_directory)?;
        self.project_roots
            .write()
            .insert(request.run_id.clone(), root.clone());
        let base = self._ensure_git_repo(&root)?;
        self._create_worktree(&root, request.index, &request.run_id, &base)
    }

    fn resolve_handoff(
        &self,
        working_directory: &Path,
        start_from: &str,
        require_existing: bool,
    ) -> Result<WorkspaceHandoff> {
        if !matches!(start_from, "latest" | "working") {
            return Err("start_from must be 'latest' or 'working'".into());
        }
        let root = resolve(working_directory)?;
        let head = if require_existing {
            _get_head_sha(&root)?
                .ok_or("Isolated workflow requires a Git repository with an existing commit")?
        } else {
            self._ensure_git_repo(&root)?
        };
        let reference = Self::_handoff_ref(&root)?;
        let (code, previous, _) = run(
            &root,
            &["rev-parse", "--verify", &format!("{reference}^{{commit}}")],
        )?;
        let previous_sha = if code != 0 {
            if run(&root, &["show-ref", "--verify", &reference])?.0 == 0 {
                return Err("Stored swarm handoff points to an invalid commit".into());
            }
            None
        } else {
            Some(previous)
        };
        let base_sha = match previous_sha.as_deref() {
            Some(previous) if start_from != "working" => {
                if run(&root, &["merge-base", "--is-ancestor", &head, previous])?.0 != 0 {
                    return Err("Working branch diverged from its saved swarm integration. Use start_from='working' to explicitly begin a new chain; the old integration commit will remain reachable until replaced.".into());
                }
                previous.into()
            }
            _ => head.clone(),
        };
        Ok(WorkspaceHandoff {
            base_sha,
            previous_sha,
            checkout_sha: head,
            r#ref: reference,
        })
    }

    fn publish_handoff(
        &self,
        working_directory: &Path,
        lease: &WorkspaceLease,
        handoff: &WorkspaceHandoff,
    ) -> Result<String> {
        let root = resolve(working_directory)?;
        let reference = Self::_handoff_ref(&root)?;
        let checkout = _get_head_sha(&root)?;
        if reference != handoff.r#ref || checkout.as_deref() != Some(&handoff.checkout_sha) {
            return Err("Checkout branch or HEAD changed during the swarm run; the integration branch is preserved, but the handoff was not published".into());
        }
        let (code, sha, error) = run(&lease.path, &["rev-parse", "--verify", "HEAD"])?;
        if code != 0 {
            return Err(format!("Cannot publish swarm integration: {error}"));
        }
        if run(
            &lease.path,
            &["merge-base", "--is-ancestor", &lease.base_sha, &sha],
        )?
        .0 != 0
        {
            return Err("Integration does not contain the original execution base".into());
        }
        if self.has_uncommitted_changes(lease)? {
            return Err("Cannot publish a dirty integration worktree".into());
        }
        let old = handoff
            .previous_sha
            .clone()
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "0".repeat(sha.len()));
        let (code, _, error) = run(&root, &["update-ref", &reference, &sha, &old])?;
        if code != 0 {
            return Err(format!("Another swarm run advanced the integration handoff while this run was executing; your integration branch is preserved for recovery. {error}"));
        }
        Ok(sha)
    }

    fn prepare(
        &self,
        working_directory: &Path,
        run_id: &str,
        count: i64,
        base_sha: Option<&str>,
    ) -> Result<Vec<WorkspaceLease>> {
        self._prepare_with(
            working_directory,
            run_id,
            count,
            base_sha,
            |root, index, id, base| self._create_worktree(root, index, id, base),
            |root, lease| self._cleanup_worktree(root, lease),
        )
    }
    fn create_integration(
        &self,
        working_directory: &Path,
        run_id: &str,
        slot: i64,
        base_sha: Option<&str>,
    ) -> Result<WorkspaceLease> {
        let root = resolve(working_directory)?;
        let base = match base_sha.filter(|s| !s.is_empty()) {
            Some(s) => s.into(),
            None => self._ensure_git_repo(&root)?,
        };
        self.project_roots
            .write()
            .insert(run_id.into(), root.clone());
        self._create_worktree(&root, slot, run_id, &base)
    }
    fn has_snapshot(
        &self,
        working_directory: &Path,
        base_sha: &str,
        snapshot_sha: &str,
    ) -> Result<bool> {
        Ok(run(
            working_directory,
            &["merge-base", "--is-ancestor", base_sha, snapshot_sha],
        )?
        .0 == 0)
    }
    fn create_integration_review(
        &self,
        source: &WorkspaceLease,
        slot: i64,
    ) -> Result<WorkspaceLease> {
        if self.has_uncommitted_changes(source)? {
            return Err("Cannot review a dirty integration worktree".into());
        }
        let revision =
            _get_head_sha(&source.path)?.ok_or("Cannot resolve integrated revision for review")?;
        self.create_integration(
            &self._run_root(source)?,
            &source.run_id,
            slot,
            Some(&revision),
        )
    }
    fn validate_integration(
        &self,
        lease: &WorkspaceLease,
        predecessors: &[WorkspaceLease],
    ) -> Result<()> {
        if predecessors.is_empty() {
            return Err("Integration requires at least one predecessor".into());
        }
        let cwd = &lease.path;
        if run(cwd, &MERGE_HEAD)?.0 == 0 {
            return Err("Integration has an unfinished Git merge".into());
        }
        let (code, unresolved, error) = run(cwd, &["diff", "--name-only", "--diff-filter=U"])?;
        if code != 0 || !unresolved.is_empty() {
            return Err(format!(
                "Integration has unresolved index entries: {}",
                detail(&unresolved, &error)
            ));
        }
        let (code, dirty, error) = run(cwd, &["status", "--porcelain", "--untracked-files=no"])?;
        if code != 0 || !dirty.is_empty() {
            return Err(format!(
                "Integration worktree has uncommitted tracked changes: {}",
                detail(&dirty, &error)
            ));
        }
        for source in predecessors {
            if source.run_id != lease.run_id {
                return Err("Integration cannot mix workspaces from different runs".into());
            }
            let sha = snapshot(source)?
                .ok_or_else(|| format!("Missing predecessor commit: {}", source.branch))?;
            if run(cwd, &["merge-base", "--is-ancestor", &sha, "HEAD"])?.0 != 0 {
                return Err(format!(
                    "Integration is missing predecessor: {}",
                    source.branch
                ));
            }
        }
        let (code, paths, error) = run(
            cwd,
            &["diff", "--name-only", &format!("{}..HEAD", lease.base_sha)],
        )?;
        if code != 0 {
            return Err(format!("Cannot inspect integrated files: {error}"));
        }
        for name in paths.lines().filter(|s| !s.is_empty()) {
            if conflict_markers(&cwd.join(name))? {
                return Err(format!("Conflict markers remain in {name}"));
            }
        }
        Ok(())
    }

    fn inherit(
        &self,
        lease: &WorkspaceLease,
        predecessors: &[WorkspaceLease],
    ) -> Result<WorkspaceLease> {
        if predecessors.is_empty() {
            return Ok(lease.clone());
        }
        let path = &lease.path;
        if !checked(path, &["status", "--porcelain", "--untracked-files=no"])?.is_empty() {
            return Err(format!("Task {} worktree is not clean", lease.index + 1));
        }
        let mut heads = vec![];
        for predecessor in predecessors {
            if predecessor.run_id != lease.run_id {
                return Err("Cross-run dependency worktree rejected".into());
            }
            heads
                .push(snapshot(predecessor)?.ok_or_else(|| {
                    format!("Dependency {} has no commit", predecessor.index + 1)
                })?);
        }
        checked(path, &["reset", "--hard", &heads[0]])?;
        for head in &heads[1..] {
            let (code, _, error) = merge(path, head)?;
            if code != 0 {
                run(path, &["merge", "--abort"])?;
                checked(path, &["reset", "--hard", &heads[0]])?;
                return Err(format!(
                    "Task {}: conflicting predecessor branches: {error}",
                    lease.index + 1
                ));
            }
        }
        let base_sha = _get_head_sha(path)?.ok_or("Cannot resolve merged dependency revision")?;
        Ok(WorkspaceLease {
            base_sha,
            snapshot_sha: String::new(),
            ..lease.clone()
        })
    }
    fn has_uncommitted_changes(&self, lease: &WorkspaceLease) -> Result<bool> {
        let mut ignored = _read_runtime_link_names(&lease.path)?;
        ignored.push(RUNTIME_LINK_MARKER.into());
        let (code, output, error) = run(
            &lease.path,
            &["status", "--porcelain", "--untracked-files=all"],
        )?;
        if code != 0 {
            return Err(format!("Cannot inspect dependency worktree: {error}"));
        }
        Ok(output.lines().any(|line| {
            line.chars().count() >= 4
                && !ignored.contains(&line.chars().skip(3).collect::<String>())
        }))
    }
    fn checkpoint(
        &self,
        lease: &WorkspaceLease,
        prompt: &str,
        failed: bool,
    ) -> Result<WorkspaceOutcome> {
        if failed {
            return self._summarize_uncommitted(lease);
        }
        self._commit_worktree(lease, prompt)?;
        self._summarize_committed(lease)
    }
    fn begin_merge(&self, directory: &Path, branch: &str) -> Result<Option<MergeConflict>> {
        let root = resolve(directory)?;
        let (code, dirty, _) = run(&root, &["status", "--porcelain", "--untracked-files=no"])?;
        if code != 0 || !dirty.is_empty() {
            return Err("Merge target has uncommitted tracked changes".into());
        }
        let (code, output, error) = merge(&root, branch)?;
        if code == 0 {
            return Ok(None);
        }
        let (code_paths, raw_paths, paths_error) =
            run(&root, &["diff", "--name-only", "--diff-filter=U", "-z"])?;
        let (code_head, merge_head, _) = run(&root, &MERGE_HEAD)?;
        let mut paths = raw_paths
            .split('\0')
            .filter(|p| !p.is_empty())
            .map(str::to_owned)
            .collect::<Vec<_>>();
        paths.sort();
        if code_paths != 0 || code_head != 0 || paths.is_empty() || merge_head.is_empty() {
            run(&root, &["merge", "--abort"])?;
            return Err(format!(
                "Git merge failed without resolvable file conflicts: {:.500}",
                detail(&error, detail(&paths_error, &output))
            ));
        }
        Ok(Some(MergeConflict {
            directory: root,
            branch: branch.into(),
            paths,
        }))
    }
    fn complete_merge(&self, conflict: &MergeConflict) -> Result<()> {
        let root = resolve(&conflict.directory)?;
        if run(&root, &MERGE_HEAD)?.0 != 0 {
            return Err("No merge in progress".into());
        }
        for path in &conflict.paths {
            if conflict_markers(&root.join(path))? {
                return Err(format!("Unresolved conflict markers in {path}"));
            }
        }
        let (code, unstaged, error) = run(&root, &["diff", "--name-only", "-z"])?;
        if code != 0 {
            return Err(detail(&error, "Cannot inspect merge changes").into());
        }
        let unrelated = unstaged
            .split('\0')
            .filter(|s| !s.is_empty() && !conflict.paths.iter().any(|p| p == s))
            .collect::<BTreeSet<_>>();
        if !unrelated.is_empty() {
            return Err(format!(
                "Merge agent modified unrelated files: {}",
                unrelated.into_iter().collect::<Vec<_>>().join(", ")
            ));
        }
        let mut args = vec!["add", "-A", "--"];
        args.extend(conflict.paths.iter().map(String::as_str));
        checked(&root, &args)?;
        let (code, unresolved, error) = run(&root, &["diff", "--name-only", "--diff-filter=U"])?;
        if code != 0 || !unresolved.is_empty() {
            return Err(format!(
                "Unresolved Git index entries: {}",
                detail(&unresolved, &error)
            ));
        }
        checked(
            &root,
            &[
                "-c",
                "user.name=subagent",
                "-c",
                "user.email=subagent@local",
                "commit",
                "--no-edit",
            ],
        )?;
        Ok(())
    }
    fn abort_merge(&self, conflict: &MergeConflict) -> Result<()> {
        let root = resolve(&conflict.directory)?;
        if run(&root, &MERGE_HEAD)?.0 == 0 {
            checked(&root, &["merge", "--abort"])?;
        }
        Ok(())
    }
    fn merge_into_working_branch(
        &self,
        working_directory: &Path,
        leases: &[WorkspaceLease],
    ) -> Result<String> {
        if leases.is_empty() {
            return Ok("merge: no implementation changes".into());
        }
        let mut completed: Vec<&str> = vec![];
        for lease in leases {
            let previous = if completed.is_empty() {
                "none".into()
            } else {
                completed.join(", ")
            };
            match self.begin_merge(working_directory, &lease.branch) {
                Err(e) => return Ok(format!("merge: not performed ({e}); merged: {previous}")),
                Ok(Some(conflict)) => {
                    self.abort_merge(&conflict)?;
                    return Ok(format!(
                        "merge: failed on {}; merged: {previous}; remaining branches retained",
                        lease.branch
                    ));
                }
                Ok(None) => completed.push(&lease.branch),
            }
        }
        Ok(format!("merge: ok; branches: {}", completed.join(", ")))
    }
    fn changed_ranges(&self, lease: &WorkspaceLease) -> Result<IndexMap<String, Vec<String>>> {
        Ok(git_changed_ranges(lease))
    }
    fn finalize(
        &self,
        lease: &WorkspaceLease,
        prompt: &str,
        failed: bool,
    ) -> Result<WorkspaceOutcome> {
        let root = self._run_root(lease)?;
        let outcome = match self.checkpoint(lease, prompt, failed) {
            Ok(outcome) if failed && outcome.has_changes => {
                log::warn!(
                    "workspace: keeping failed subagent worktree with changes: {}",
                    lease.path.display()
                );
                return Ok(outcome);
            }
            Ok(outcome) => outcome,
            Err(error) => {
                log::warn!(
                    "workspace: finalize sub={} failed: {error}",
                    lease.index + SUBAGENT_INDEX_OFFSET
                );
                WorkspaceOutcome::default()
            }
        };
        self._cleanup_worktree(&root, lease)?;
        Ok(outcome)
    }
    fn release(&self, lease: &WorkspaceLease) -> Result<()> {
        self._cleanup_worktree(&self._run_root(lease)?, lease)
    }
}

fn merge(root: &Path, branch: &str) -> Result<GitOutput> {
    run(
        root,
        &[
            "-c",
            "user.name=subagent",
            "-c",
            "user.email=subagent@local",
            "merge",
            "--no-ff",
            "--no-edit",
            branch,
        ],
    )
}
fn snapshot(lease: &WorkspaceLease) -> Result<Option<String>> {
    if lease.snapshot_sha.is_empty() {
        _get_head_sha(&lease.path)
    } else {
        Ok(Some(lease.snapshot_sha.clone()))
    }
}
fn conflict_markers(path: &Path) -> Result<bool> {
    if !path.is_file() {
        return Ok(false);
    }
    let text = decode_text(&fs::read(path).map_err(err)?);
    Ok(text.lines().any(|line| {
        ["<<<<<<< ", "=======", ">>>>>>> ", "||||||| "]
            .iter()
            .any(|prefix| line.starts_with(prefix))
    }))
}
pub fn _run_git(cwd: &Path, args: &[&str], check: bool, index: Option<&Path>) -> Result<GitOutput> {
    let mut command = Command::new("git");
    command.current_dir(cwd).args(args);
    if cfg!(windows) {
        command.env("PYTHONUTF8", "1");
    } else {
        command.env("LC_ALL", "C.UTF-8").env("LANG", "C.UTF-8");
    }
    if let Some(index) = index {
        command.env("GIT_INDEX_FILE", index);
    }
    let result =
        capture(&mut command, None, Duration::from_secs(30)).map_err(|e| match e.kind() {
            io::ErrorKind::NotFound => "Git executable was not found".into(),
            io::ErrorKind::TimedOut => format!("Git {} timed out", args[0]),
            _ => e.to_string(),
        })?;
    let code = exit_code(result.status);
    let output = decode_text(&result.stdout).trim().to_owned();
    let error = decode_text(&result.stderr).trim().to_owned();
    if check && code != 0 {
        return Err(format!(
            "Git {} failed with exit code {code}: {}",
            args.join(" "),
            detail(&error, &output)
        ));
    }
    Ok((code, output, error))
}
fn run(cwd: &Path, args: &[&str]) -> Result<GitOutput> {
    _run_git(cwd, args, false, None)
}
fn checked(cwd: &Path, args: &[&str]) -> Result<String> {
    Ok(_run_git(cwd, args, true, None)?.1)
}
fn optional(cwd: &Path, args: &[&str], index: Option<&Path>) -> Result<String> {
    let (code, text, _) = _run_git(cwd, args, false, index)?;
    Ok(if code == 0 { text } else { String::new() })
}
fn _git_available() -> bool {
    let Some(paths) = std::env::var_os("PATH") else {
        return false;
    };
    std::env::split_paths(&paths).any(|p| {
        let file = p.join(if cfg!(windows) { "git.exe" } else { "git" });
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.metadata()
                .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
        }
        #[cfg(not(unix))]
        {
            file.is_file()
        }
    })
}
fn _is_git_repo(root: &Path) -> Result<bool> {
    Ok(_git_available() && run(root, &["rev-parse", "--is-inside-work-tree"])?.0 == 0)
}
fn _get_head_sha(root: &Path) -> Result<Option<String>> {
    let head = optional(root, &["rev-parse", "HEAD"], None)?;
    Ok((!head.is_empty()).then_some(head))
}
fn _ensure_git_identity(root: &Path) -> Result<()> {
    for (field, default) in [("user.name", "subagent"), ("user.email", "subagent@local")] {
        if optional(root, &["config", field], None)?.is_empty() {
            checked(root, &["config", field, default])?;
        }
    }
    Ok(())
}
#[cfg(unix)]
fn _link_runtime_target(source: &Path, destination: &Path) -> Result<bool> {
    if let Err(e) = std::os::unix::fs::symlink(source, destination) {
        log::warn!("Runtime link {} failed: {e}", destination.display());
        return Ok(false);
    }
    Ok(true)
}
#[cfg(windows)]
fn _link_runtime_target(source: &Path, destination: &Path) -> Result<bool> {
    use std::os::windows::fs::{symlink_dir, symlink_file};
    link_windows_runtime_with(
        source,
        destination,
        |from, to, dir| {
            if dir {
                symlink_dir(from, to)
            } else {
                symlink_file(from, to)
            }
        },
        |src, dst| {
            capture(
                Command::new("cmd")
                    .args(["/c", "mklink", "/J"])
                    .arg(dst)
                    .arg(src),
                None,
                Duration::from_secs(10),
            )
        },
    )
}

pub fn link_windows_runtime_with(
    source: &Path,
    destination: &Path,
    symlink: impl FnOnce(&Path, &Path, bool) -> std::io::Result<()>,
    junction: impl FnOnce(&Path, &Path) -> std::io::Result<std::process::Output>,
) -> Result<bool> {
    let dir = source.is_dir();
    if symlink(source, destination, dir).is_ok() {
        return Ok(true);
    }
    if !dir {
        return Err(format!("Cannot link live runtime file {} in worktree; enable Windows Developer Mode or grant symbolic link privilege",source.display()));
    }
    let out = junction(source, destination).map_err(err)?;
    if out.status.success() {
        log::debug!(
            "Runtime junction {} -> {}",
            destination.display(),
            source.display()
        );
        return Ok(true);
    }
    Err(format!("Cannot provide live writable runtime directory {} in worktree (junction command exited {})",source.display(),exit_code(out.status)))
}
fn _read_runtime_link_names(worktree: &Path) -> Result<Vec<String>> {
    let marker = worktree.join(RUNTIME_LINK_MARKER);
    if !marker.is_file() {
        return Ok(vec![]);
    }
    let data = fs::read_to_string(&marker).map_err(|e| {
        format!(
            "Failed to read runtime link marker {}: {e}",
            marker.display()
        )
    })?;
    Ok(data
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect())
}
fn _remove_runtime_links_from_index(worktree: &Path, index: Option<&Path>) -> Result<()> {
    let mut names = _read_runtime_link_names(worktree)?;
    names.push(RUNTIME_LINK_MARKER.into());
    for name in names {
        _run_git(
            worktree,
            &["rm", "--cached", "-f", "--ignore-unmatch", &name],
            false,
            index,
        )?;
    }
    Ok(())
}
fn _setup_symlinks(worktree: &Path, root: &Path) -> Result<()> {
    let mut created = Vec::new();
    for name in RUNTIME_LINK_NAMES {
        let source = root.join(name);
        let destination = worktree.join(name);
        if !source.exists() || destination.exists() || destination.is_symlink() {
            continue;
        }
        if _link_runtime_target(&source, &destination)? {
            log::debug!(
                "Runtime link {} -> {}",
                destination.display(),
                source.display()
            );
            created.push(name);
        }
    }
    if !created.is_empty() {
        let marker = worktree.join(RUNTIME_LINK_MARKER);
        fs::write(&marker, format!("{}\n", created.join("\n"))).map_err(|e| {
            format!(
                "Failed to write runtime link marker {}: {e}",
                marker.display()
            )
        })?;
    }
    Ok(())
}
#[cfg(windows)]
fn _remove_windows_junctions(path: &Path) -> Result<()> {
    for name in _read_runtime_link_names(path)? {
        let target = path.join(name);
        if !target.exists() {
            continue;
        }
        if target.is_symlink() {
            if target.is_dir() {
                fs::remove_dir(&target).map_err(err)?
            } else {
                fs::remove_file(&target).map_err(err)?
            }
        } else if target.is_dir() {
            let output = capture(
                Command::new("cmd").args(["/c", "rmdir"]).arg(&target),
                None,
                Duration::from_secs(10),
            )
            .map_err(err)?;
            if !output.status.success() {
                return Err(format!(
                    "Failed to remove runtime junction {} (exit {})",
                    target.display(),
                    exit_code(output.status)
                ));
            }
        }
    }
    Ok(())
}
fn _split_lines(text: &str) -> Vec<String> {
    text.lines()
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned)
        .collect()
}
fn _commit_message(prompt: &str) -> String {
    let first = prompt
        .trim()
        .split([
            '\r', '\n', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
            '\u{2029}',
        ])
        .next()
        .unwrap_or_default();
    if first.chars().count() > 80 {
        format!(
            "subagent: {}...",
            first.chars().take(77).collect::<String>()
        )
    } else {
        format!("subagent: {}", detail(first, "task"))
    }
}
