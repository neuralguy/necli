use serde::{Deserialize, Serialize};

/// Store modified, added and deleted line counts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Copy, Eq, Default)]
#[serde(default)]
pub struct LineStats {
    pub modified: i64,
    pub added: i64,
    pub deleted: i64,
}

/// Store one changed path and its line counts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct GitFile {
    pub path: String,
    pub old_path: Option<String>,
    pub status: String,
    pub stats: LineStats,
}

impl Default for GitFile {
    fn default() -> Self {
        Self {
            path: Default::default(),
            old_path: Default::default(),
            status: "M".into(),
            stats: Default::default(),
        }
    }
}

/// Store repository branch and changed-file facts
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct GitSnapshot {
    pub root: String,
    pub branch: String,
    pub files: Vec<GitFile>,
}

/// Store commit identifiers and display metadata
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct GitCommit {
    pub sha: String,
    pub short_sha: String,
    pub date: String,
    pub subject: String,
    pub author: String,
}

/// Carry a repository operation failure
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GitError(pub String);
impl std::fmt::Display for GitError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}
impl std::error::Error for GitError {}
impl From<String> for GitError {
    fn from(message: String) -> Self {
        Self(message)
    }
}

impl std::ops::Add for LineStats {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            modified: self.modified + other.modified,
            added: self.added + other.added,
            deleted: self.deleted + other.deleted,
        }
    }
}
impl std::ops::AddAssign for LineStats {
    fn add_assign(&mut self, other: Self) {
        *self = *self + other;
    }
}
impl GitSnapshot {
    pub fn total(&self) -> LineStats {
        self.files
            .iter()
            .fold(LineStats::default(), |stats, file| stats + file.stats)
    }
}
