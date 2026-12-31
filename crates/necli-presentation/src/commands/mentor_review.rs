use super::{
    definitions::contracts::{
        CardDecoration, CardDetails, CommandUi, MenuItem, MenuPresentation, SlashResult,
    },
    mentor::{self, Mentor, MentorBuffer, MentorEvaluation, MentorMenu, MentorSession},
    models::{ModelMenuOptions, ModelSelector},
};
use crate::{
    application::{agent::loop_kernel::LoopError, sessions::service::SharedSession},
    application::{
        frontend::dependencies::FrontendServices, prompts::runtime_events::format_runtime_event,
    },
    core::models::{primitives::JsonMap, providers::ModelConfigurationView},
    core::ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    infrastructure::shell_process::capture,
    localization::Localization,
};
use futures::future::BoxFuture;
use parking_lot::Mutex;
use regex::Regex;
use serde_json::json;
use std::{
    collections::HashSet,
    path::Path,
    process::{Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, LazyLock,
    },
    time::Duration,
};

static HUNK: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"\+(\d+)(?:,(\d+))?").expect("unified diff hunk expression"));

pub fn parse_changed_files(diff: &str) -> String {
    let mut file = "";
    let mut spans = Vec::new();
    let mut seen = HashSet::new();
    for line in diff.lines() {
        if let Some(path) = line.strip_prefix("+++ b/") {
            file = path;
        } else if line.starts_with("@@ ") && !file.is_empty() {
            let Some(parts) = HUNK.captures(line) else {
                continue;
            };
            let Ok(start) = parts[1].parse::<u64>() else {
                continue;
            };
            let count = parts
                .get(2)
                .and_then(|count| count.as_str().parse::<u64>().ok())
                .unwrap_or(1);
            let end = start.saturating_add(count.saturating_sub(1));
            let span = format!("{file}:{start}-{end}");
            if seen.insert(span.clone()) {
                spans.push(span);
            }
        }
    }
    spans.join("\n")
}

pub fn mentor_changed_files(workdir: &Path) -> String {
    let mut git = Command::new("git");
    git.args(["diff", "--unified=0", "--no-ext-diff"])
        .current_dir(workdir)
        .stdin(Stdio::null());
    capture(&mut git, None, Duration::from_secs(3))
        .ok()
        .map(|result| parse_changed_files(&String::from_utf8_lossy(&result.stdout)))
        .unwrap_or_default()
}

pub type ContinueWork =
    dyn Fn(MentorEvaluation) -> BoxFuture<'static, Result<bool, String>> + Send + Sync;
pub type ReviewBuffer = dyn Fn() -> Option<Arc<dyn MentorBuffer>> + Send + Sync;

#[derive(Default)]
struct ReviewTask {
    text: String,
    pending: Vec<String>,
    final_report: String,
    session: Option<Arc<MentorSession>>,
    epoch: u64,
}
#[derive(Default)]
pub struct MentorReview {
    running: AtomicBool,
    state: Mutex<ReviewTask>,
}
struct FinishReview<'a>(&'a AtomicBool, &'a (dyn Fn() + Send + Sync));
impl Drop for FinishReview<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
        self.1();
    }
}

impl MentorReview {
    pub fn bind(&self, text: String, session: Arc<MentorSession>) {
        self.clear_mentor();
        let mut state = self.state.lock();
        state.text = text;
        state.session = Some(session);
    }
    pub fn append_message(&self, text: &str) -> String {
        let mut review = self.state.lock();
        if !review.text.is_empty() {
            review.text.push_str("\n\nAdditional user message:\n");
        }
        review.text.push_str(text);
        review.text.clone()
    }
    pub fn feedback_context(&self) -> (String, String) {
        let review = self.state.lock();
        (
            review.text.clone(),
            review
                .session
                .as_ref()
                .map(|session| session.mentor.model_id.clone())
                .unwrap_or_default(),
        )
    }
    pub fn clear_mentor(&self) {
        let mut state = self.state.lock();
        if let Some(session) = state.session.take() {
            if self.running.load(Ordering::Acquire) {
                session.cancel_active_review();
            }
            session.reset();
        }
        state.text.clear();
        state.pending.clear();
        state.final_report.clear();
        state.epoch = state.epoch.wrapping_add(1);
    }
    pub fn final_report(&self) -> String {
        self.state.lock().final_report.clone()
    }
    #[allow(clippy::too_many_arguments)]
    pub async fn evaluate_completed_mentor(
        &self,
        current: &SharedSession,
        settings: &dyn SettingsPort,
        diagnostics: &dyn DiagnosticSink,
        ui: &dyn CommandUi,
        waiting: &(dyn Fn() -> bool + Send + Sync),
        buffer: &ReviewBuffer,
        activity: &(dyn Fn(&str) + Send + Sync),
        verdict: &(dyn Fn(&str) + Send + Sync),
        refresh: &(dyn Fn() + Send + Sync),
        continue_work: &ContinueWork,
    ) -> Result<(), String> {
        let is_enabled = || {
            settings
                .get("mentor_enabled", false.into())
                .as_bool()
                .unwrap_or(false)
        };
        if !is_enabled() || waiting() {
            return Ok(());
        }
        let (task, session, epoch) = {
            let state = self.state.lock();
            let Some(session) = state.session.clone().filter(|_| !state.text.is_empty()) else {
                return Ok(());
            };
            (state.text.clone(), session, state.epoch)
        };
        if self.running.swap(true, Ordering::AcqRel) {
            return Ok(());
        }
        let _guard = FinishReview(&self.running, refresh);
        let max_rounds = settings
            .get("mentor_max_rounds", 10.into())
            .as_u64()
            .unwrap_or(10);
        let active = || is_enabled() && self.state.lock().epoch == epoch;
        let publish_verdict = |label: &str| {
            // Clearing the review invalidates its view before that view can
            // receive another update. Hold the epoch through this synchronous
            // callback so cancelled work cannot repopulate a cleared row.
            let owner = self.state.lock();
            if owner.epoch != epoch || !is_enabled() {
                return false;
            }
            verdict(label);
            true
        };
        for _ in 0..max_rounds {
            if !active() || waiting() {
                return Ok(());
            }
            let assistant = {
                let locked = current.lock();
                locked
                    .messages
                    .iter()
                    .rev()
                    .find(|message| message.role == "assistant")
                    .map(|message| message.content())
                    .transpose()?
                    .unwrap_or_default()
            };
            activity("working");
            let workdir = session.working_dir.clone();
            let changed =
                tokio::task::spawn_blocking(move || mentor_changed_files(Path::new(&workdir)))
                    .await
                    .map_err(|e| e.to_string())?;
            let evaluation = match session.review(&task, &assistant, &changed, buffer()).await {
                Ok(result) => result,
                Err(LoopError::Cancelled) => {
                    publish_verdict("cancelled");
                    return Ok(());
                }
                Err(error) => {
                    if !publish_verdict("error") {
                        return Ok(());
                    }
                    let detail = error.to_string();
                    let args = json!({"error":detail});
                    diagnostics.record(
                        "error",
                        "mentor.review_failed",
                        "Mentor review failed",
                        args.as_object().unwrap(),
                    );
                    let text = Localization::new(settings)
                        .t("mentor.review_failed", args.as_object().unwrap())
                        .unwrap_or(detail);
                    ui.print_static(format!("\n{text}\n"));
                    return Ok(());
                }
            };
            if !publish_verdict(&evaluation.verdict) {
                return Ok(());
            }
            if evaluation.verdict == "PASS" {
                let mut state = self.state.lock();
                if state.epoch != epoch {
                    return Ok(());
                }
                state.text.clear();
                state.pending.clear();
                session.reset();
                drop(state);
                activity("done");
                return Ok(());
            }
            {
                let mut state = self.state.lock();
                if state.epoch != epoch {
                    return Ok(());
                }
                state.final_report = evaluation.report.clone();
            }
            if !continue_work(evaluation).await? {
                return Ok(());
            }
        }
        diagnostics.record(
            "warning",
            "mentor.max_rounds",
            "Mentor returned control after reaching the review limit",
            json!({"max_rounds":max_rounds}).as_object().unwrap(),
        );
        Ok(())
    }
}

struct MenuUi {
    settings: Arc<dyn SettingsPort>,
    ui: Arc<dyn CommandUi>,
}
impl MentorMenu for MenuUi {
    fn translate(&self, key: &str) -> String {
        Localization::new(self.settings.as_ref())
            .t(key, &Default::default())
            .unwrap_or_else(|_| key.into())
    }
    fn separator(&self) -> String {
        self.settings
            .get("symbols.separator", " · ".into())
            .as_str()
            .unwrap_or(" · ")
            .to_owned()
    }
    fn settings_menu(
        &self,
        title: String,
        subtitle: String,
        items: Vec<JsonMap>,
    ) -> BoxFuture<'_, Result<Option<usize>, String>> {
        let mut mapped = Vec::new();
        let mut positions = Vec::new();
        let mut decorations = Vec::new();
        for (original, item) in items.into_iter().enumerate() {
            if item
                .get("divider_before")
                .and_then(|v| v.as_bool())
                .unwrap_or_default()
            {
                mapped.push(MenuItem::separator());
                positions.push(None);
                decorations.push(CardDecoration::default());
            }
            mapped.push(MenuItem {
                label: item
                    .get("label")
                    .and_then(|v| v.as_str())
                    .unwrap_or_default()
                    .into(),
                value: item
                    .get("value")
                    .and_then(|v| v.as_str())
                    .unwrap_or_default()
                    .into(),
                ..Default::default()
            });
            positions.push(Some(original));
            decorations.push(CardDecoration {
                label_role: match item.get("role").and_then(|v| v.as_str()) {
                    Some("error") => "error",
                    _ => "",
                },
                ..Default::default()
            });
        }
        let details = CardDetails {
            decorations,
            ..Default::default()
        };
        Box::pin(async move {
            let chosen = self
                .ui
                .choose_local(
                    title,
                    subtitle,
                    mapped,
                    0,
                    false,
                    MenuPresentation::Form(details),
                )
                .await;
            Ok(chosen.and_then(|index| positions.get(index).copied().flatten()))
        })
    }
    fn select_api_model_menu(
        &self,
        models: Vec<ModelConfigurationView>,
        current_id: String,
        current_provider_id: String,
        groups: Vec<String>,
        title: String,
        catalog: bool,
    ) -> BoxFuture<'_, Result<Option<usize>, String>> {
        Box::pin(async move {
            let options = ModelMenuOptions {
                current_id,
                current_provider_id,
                group_labels: Some(groups),
                title,
                catalog,
                ..Default::default()
            };
            Ok(self
                .ui
                .choose_models(ModelSelector::new(self.settings.clone(), models, options)?)
                .await)
        })
    }
}

pub fn mentor_feedback(task: &str, report: &str) -> Result<String, String> {
    format_runtime_event(
        "mentor_review",
        &format!("Address every finding and continue working on the user task. Do not stop until the mentor accepts the result\n\nUser task:\n{task}\n\n{report}"),
    )
}

pub async fn configure_review<R, M, L>(
    services: &FrontendServices<R, M, L>,
    ui: Arc<dyn CommandUi>,
    clear: impl Fn() + Send + Sync,
) -> Result<SlashResult, String> {
    let settings = services.settings.clone();
    let mut enabled = settings
        .get("mentor_enabled", false.into())
        .as_bool()
        .unwrap_or(false);
    let adapter = MenuUi {
        settings: settings.clone(),
        ui,
    };
    let mut result = SlashResult::default();
    loop {
        let saved = mentor::_resolve_saved_model(services);
        let rounds = settings
            .get("mentor_max_rounds", 10.into())
            .as_i64()
            .unwrap_or(10);
        let label = saved
            .as_ref()
            .map(|(_, _, label)| label.as_str())
            .unwrap_or("—");
        match mentor::mentor_menu(enabled, label, rounds, &adapter).await? {
            None => return Ok(result),
            Some(0) => {
                enabled = !enabled;
                settings.set_value("mentor_enabled", enabled.into())?;
                clear();
                result.mentor = if enabled {
                    saved.map(|(provider_id, model_id, model_label)| Mentor {
                        provider_id,
                        model_id,
                        model_label,
                    })
                } else {
                    None
                };
                result.mentor_action = (!enabled).then(|| "disable".into());
            }
            Some(1) => {
                if let Some(model) = mentor::configure_mentor(services, &adapter).await? {
                    clear();
                    if enabled {
                        result.mentor = Some(model);
                        result.mentor_action = None;
                    }
                }
            }
            Some(2) => {
                let prompt = Localization::new(settings.as_ref())
                    .t(
                        "mentor.rounds_prompt",
                        json!({"current":rounds}).as_object().unwrap(),
                    )
                    .unwrap_or_else(|_| adapter.translate("mentor.rounds"));
                if let Some(text) = adapter.ui.ask_text(prompt, None).await {
                    if let Some(rounds) =
                        text.trim().parse::<i64>().ok().filter(|rounds| *rounds > 0)
                    {
                        settings.set_value("mentor_max_rounds", rounds.into())?;
                    }
                }
            }
            Some(3) => {
                if let Some(text) = adapter
                    .ui
                    .ask_text(adapter.translate("mentor.instructions"), None)
                    .await
                {
                    settings.set_value("mentor_instructions", text.trim().into())?;
                    result.mentor_action = Some("instructions".into());
                    result.mentor_text = text;
                    return Ok(result);
                }
            }
            Some(4) => {
                clear();
                result.mentor_action = Some("clear".into());
                return Ok(result);
            }
            _ => return Ok(result),
        }
    }
}
