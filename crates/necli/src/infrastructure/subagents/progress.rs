use super::super::configuration::paths::safe_child_path;
use crate::{
    application::agent::subagents::{
        format::format_subagent_block,
        store::{SubagentStore, SubagentStoreFactory},
    },
    core::{model_mapper::string_repr, models::subagents::SubagentResult},
};
use std::{
    fs::{self, OpenOptions},
    future::Future,
    io::{self, Write},
    path::PathBuf,
    pin::Pin,
    sync::Arc,
};
use tokio::sync::Mutex;

pub struct ProgressRepository {
    pub run_directory: PathBuf,
    pub progress_path: PathBuf,
    pub shared_path: PathBuf,
    lock: Mutex<()>,
}
fn native(text: &str) -> String {
    if cfg!(windows) {
        text.replace('\n', "\r\n")
    } else {
        text.to_string()
    }
}
impl ProgressRepository {
    pub fn new(directory: impl Into<PathBuf>) -> Self {
        let run_directory = directory.into();
        Self {
            progress_path: run_directory.join("progress.md"),
            shared_path: run_directory.join("shared.md"),
            run_directory,
            lock: Mutex::new(()),
        }
    }
    pub fn initialize(&self, total: i64) -> io::Result<()> {
        fs::create_dir_all(&self.run_directory)?;
        fs::create_dir_all(self.run_directory.join("results"))?;
        fs::write(&self.progress_path,native(&format!("# Subagent progress ({total} tasks)\n\nEach subagent is appended here the moment it finishes\n\n")))
    }
    pub async fn append(&self, result: &SubagentResult) -> io::Result<()> {
        let block = format_subagent_block(result, None);
        let _guard = self.lock.lock().await;
        fs::write(
            self.run_directory
                .join("results")
                .join(format!("{}.md", result.task_index + 1)),
            native(&format!("{block}\n")),
        )?;
        OpenOptions::new()
            .append(true)
            .create(true)
            .open(&self.progress_path)?
            .write_all(native(&format!("{block}\n\n")).as_bytes())
    }
}
impl SubagentStore for ProgressRepository {
    fn run_directory(&self) -> PathBuf {
        self.run_directory.clone()
    }
    fn progress_path(&self) -> PathBuf {
        self.progress_path.clone()
    }
    fn shared_path(&self) -> PathBuf {
        self.shared_path.clone()
    }
    fn initialize(&self, total: i64) -> Result<(), String> {
        Self::initialize(self, total).map_err(|e| e.to_string())
    }
    fn append(
        &self,
        result: SubagentResult,
        _total: i64,
    ) -> Pin<Box<dyn Future<Output = Result<(), String>> + Send + '_>> {
        Box::pin(async move { Self::append(self, &result).await.map_err(|e| e.to_string()) })
    }
}
pub struct ProgressStoreFactory {
    pub root: PathBuf,
}
impl ProgressStoreFactory {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }
    pub fn call(&self, run_id: &str) -> Result<ProgressRepository, String> {
        let directory = safe_child_path(&self.root, run_id)
            .ok_or_else(|| format!("Invalid run identifier: {}", string_repr(run_id)))?;
        Ok(ProgressRepository::new(directory))
    }
}
impl SubagentStoreFactory for ProgressStoreFactory {
    fn call(&self, run_id: &str) -> Arc<dyn SubagentStore> {
        Arc::new(Self::call(self, run_id).expect("Invalid run identifier"))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn persist_result_and_append_same_block() {
        let d = tempfile::tempdir().unwrap();
        let factory = ProgressStoreFactory::new(d.path());
        assert!(factory.call("../x").is_err());
        let repo = factory.call("run").unwrap();
        assert!(!repo.run_directory.exists());
        repo.initialize(2).unwrap();
        let result = SubagentResult {
            response: "ok".into(),
            task_index: 1,
            ..Default::default()
        };
        repo.append(&result).await.unwrap();
        let output = fs::read_to_string(repo.run_directory.join("results/2.md")).unwrap();
        assert!(fs::read_to_string(&repo.progress_path)
            .unwrap()
            .ends_with(&(output + &native("\n"))));
        assert!(!repo.shared_path.exists());
    }
}
