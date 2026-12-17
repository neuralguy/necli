use crate::application::workspace_context::{
    get_working_dir, sandbox_roots, use_sandbox, use_sandbox_async, use_working_dir,
    use_working_dir_async,
};
use futures::{
    future::{BoxFuture, Shared},
    FutureExt,
};
use std::{
    future::Future,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use tokio::task::{AbortHandle, JoinHandle};

type Outcome = Result<(), String>;

#[derive(Clone)]
pub struct MaintenanceTask {
    pub name: String,
    threaded: bool,
    abort: AbortHandle,
    cancelled: Arc<AtomicBool>,
    result: Shared<BoxFuture<'static, Outcome>>,
}
impl MaintenanceTask {
    pub fn done(&self) -> bool {
        self.abort.is_finished()
    }
    pub fn cancelled(&self) -> bool {
        self.cancelled.load(Ordering::Acquire)
    }
    pub fn cancel(&self) {
        if !self.threaded {
            self.abort.abort();
        }
    }
    pub async fn wait(&self) -> Outcome {
        self.result.clone().await
    }
}

#[derive(Default)]
pub struct MaintenanceScheduler {
    tasks: Vec<MaintenanceTask>,
}

impl MaintenanceScheduler {
    pub fn new() -> Self {
        Self::default()
    }
    fn register(
        &mut self,
        name: &str,
        threaded: bool,
        handle: JoinHandle<Outcome>,
    ) -> MaintenanceTask {
        let abort = handle.abort_handle();
        let cancelled = Arc::new(AtomicBool::new(false));
        let flag = cancelled.clone();
        let result = async move {
            match handle.await {
                Ok(result) => result,
                Err(e) if e.is_cancelled() => {
                    flag.store(true, Ordering::Release);
                    Ok(())
                }
                Err(e) => Err(e.to_string()),
            }
        }
        .boxed()
        .shared();
        let task = MaintenanceTask {
            name: name.into(),
            threaded,
            abort,
            cancelled,
            result,
        };
        self.tasks.push(task.clone());
        task
    }

    /// The two scheduling forms enforce the original threaded flag at the type boundary.
    pub fn schedule(
        &mut self,
        name: &str,
        operation: impl Future<Output = Outcome> + Send + 'static,
    ) -> MaintenanceTask {
        let future = use_sandbox_async(
            sandbox_roots(),
            use_working_dir_async(get_working_dir(), operation),
        );
        self.register(name, false, tokio::spawn(future))
    }

    pub fn schedule_threaded(
        &mut self,
        name: &str,
        operation: impl FnOnce() -> Outcome + Send + 'static,
    ) -> MaintenanceTask {
        let roots = sandbox_roots();
        let dir = get_working_dir();
        let worker = tokio::task::spawn_blocking(move || {
            use_sandbox(roots, || use_working_dir(dir, operation))
        });
        self.register(name, true, worker)
    }
    pub fn task(&self, name: &str) -> Option<MaintenanceTask> {
        self.tasks.iter().find(|t| t.name == name).cloned()
    }

    pub async fn close(&mut self) -> Outcome {
        let tasks = std::mem::take(&mut self.tasks);
        // Joining a separate task shields owned work from cancellation of close().
        tokio::spawn(Self::_close_owned_tasks(tasks))
            .await
            .map_err(|e| e.to_string())?
    }
    async fn _close_owned_tasks(tasks: Vec<MaintenanceTask>) -> Outcome {
        for task in &tasks {
            if !task.threaded && !task.done() {
                task.cancel();
            }
        }
        let results = futures::future::join_all(tasks.iter().map(MaintenanceTask::wait)).await;
        // Check threaded task results before propagating callback errors from other tasks.
        for (task, result) in tasks.iter().zip(&results) {
            if task.threaded {
                result.clone()?;
            }
        }
        for result in results {
            result?;
        }
        Ok(())
    }
}
