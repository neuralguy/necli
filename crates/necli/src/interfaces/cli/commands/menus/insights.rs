use crate::{
    core::{models::primitives::JsonMap, ports::settings::SettingsPort},
    interfaces::{
        cli::{commands::definitions::contracts::CommandUi, ui::task_indicator::TaskIndicator},
        shared::localization::Localization,
    },
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use serde_json::json;
use std::sync::Arc;
use tokio::task::JoinHandle;
pub type Progress = Arc<dyn Fn(&str) + Send + Sync>;
pub type GenerateInsights =
    Arc<dyn Fn(Progress) -> BoxFuture<'static, Result<JsonMap, String>> + Send + Sync>;

#[derive(Default)]
pub struct InsightsTasks {
    tasks: Mutex<TaskState>,
}
#[derive(Default)]
struct TaskState {
    tasks: Vec<JoinHandle<()>>,
    closed: bool,
    next_id: u64,
}
impl InsightsTasks {
    pub fn start(
        &self,
        generate: GenerateInsights,
        settings: Arc<dyn SettingsPort>,
        ui: Arc<dyn CommandUi>,
    ) -> Result<(), String> {
        let mut tasks = self.tasks.lock();
        if tasks.closed {
            return Err("Insights controller is closed".into());
        }
        tasks.tasks.retain(|task| !task.is_finished());
        tasks.next_id += 1;
        let id = tasks.next_id;
        tasks.tasks.push(tokio::spawn(async move {
            let indicator = Arc::new(Mutex::new(TaskIndicator::new(
                format!("insights-{id}"),
                "/insights",
                settings.clone(),
                ui.clone(),
            )));
            indicator.lock().start();
            let progress: Progress = {
                let (indicator, settings) = (indicator.clone(), settings.clone());
                Arc::new(move |stage| {
                    let label = if matches!(stage, "sessions" | "metrics" | "model" | "render") {
                        Localization::new(settings.as_ref())
                            .t(&format!("insights.stage_{stage}"), &Default::default())
                            .unwrap_or_else(|_| stage.into())
                    } else {
                        stage.into()
                    };
                    indicator.lock().update(&label);
                })
            };
            let result = generate(progress).await;
            indicator.lock().finish();
            let (key, args) = match result {
                Ok(value) => ("insights.done", json!({"path": value.get("report_path")})),
                Err(error) if error.contains("no sessions") => ("insights.no_sessions", json!({})),
                Err(error) => ("insights.failed", json!({"err":error})),
            };
            let localized = Localization::new(settings.as_ref())
                .t(key, args.as_object().unwrap())
                .unwrap_or_else(|_| key.into());
            if key == "insights.done" {
                ui.print_static(format!("\n{localized}\n"));
            } else {
                ui.notice(localized);
            }
        }));
        Ok(())
    }
    pub fn pending(&self) -> usize {
        self.tasks
            .lock()
            .tasks
            .iter()
            .filter(|task| !task.is_finished())
            .count()
    }
    pub async fn close(&self) {
        let tasks = {
            let mut state = self.tasks.lock();
            state.closed = true;
            std::mem::take(&mut state.tasks)
        };
        for task in &tasks {
            task.abort();
        }
        for task in tasks {
            let _ = task.await;
        }
    }
}
impl Drop for InsightsTasks {
    fn drop(&mut self) {
        for handle in &self.tasks.get_mut().tasks {
            handle.abort();
        }
    }
}

pub async fn insights_interactive(
    tasks: &InsightsTasks,
    generate: GenerateInsights,
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
) -> Result<(), String> {
    tasks.start(generate, settings, ui)
}
