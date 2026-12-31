use crate::{error, Language, Result};
use futures::future::BoxFuture;
use necli_core::{
    models::{
        events::AgentEvent,
        interaction::{PollAnswer, PollRequest},
        permission::{PermissionDecision, PermissionRequest},
        primitives::JsonMap,
        subagents::{SubagentResult, SubagentTask},
        tools::{ToolCall, ToolResult},
        usage::{cache_read_part, usage_parts},
    },
    ports::{
        cancellation::SubagentControlPort, events::EventSink,
        frontend_settings::PermissionSettings, interaction::UserInteractionPort,
        permission::PermissionPolicy,
    },
};
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc,
    },
};
use tauri::ipc::Channel;
use tokio::sync::oneshot;

mod history;
pub mod links;
pub use history::{archived_run, transcript};

struct Worker {
    control: Arc<dyn SubagentControlPort>,
    root: Option<PathBuf>,
}

pub struct Dialogue {
    pub lang: Language,
    output: Channel<Value>,
    pub permissions: Option<Arc<dyn PermissionSettings>>,
    pub supplement: Mutex<Option<oneshot::Sender<String>>>,
    pub(crate) menu_items:
        Mutex<Vec<necli_presentation::commands::definitions::contracts::MenuItem>>,
    decisions: Mutex<HashMap<String, oneshot::Sender<Value>>>,
    workers: Mutex<HashMap<(String, i64), Worker>>,
    pub stopped: AtomicBool,
    pub wake: tokio::sync::Notify,
}

impl Dialogue {
    pub fn new(output: Channel<Value>, lang: Language) -> Self {
        Self {
            lang,
            output,
            permissions: None,
            supplement: Default::default(),
            menu_items: Default::default(),
            decisions: Default::default(),
            workers: Default::default(),
            stopped: AtomicBool::new(false),
            wake: Default::default(),
        }
    }

    pub fn send(&self, value: Value) -> Result<()> {
        self.output.send(value).map_err(error)
    }

    pub(crate) async fn ask(&self, kind: &str, data: Value) -> Result<Value> {
        let id = uuid::Uuid::new_v4().to_string();
        let (tx, rx) = oneshot::channel();
        {
            let mut queue = self.decisions.lock();
            if self.stopped.load(Ordering::Acquire) {
                return Err(self.lang.tr("Ход остановлен", "Turn stopped").into());
            }
            queue.insert(id.clone(), tx);
        }
        if let Err(e) = self.send(json!({"kind":kind,"id":id,"data":data})) {
            self.decisions.lock().remove(&id);
            return Err(e);
        }
        rx.await
            .map_err(|_| self.lang.tr("Запрос закрыт", "Request closed").into())
    }

    pub fn answer(&self, id: &str, value: Value) -> Result<()> {
        self.decisions
            .lock()
            .remove(id)
            .ok_or(self.lang.tr("Запрос уже закрыт", "Request already closed"))?
            .send(value)
            .map_err(|_| {
                self.lang
                    .tr("Запрос больше не активен", "Request is no longer active")
                    .into()
            })
    }

    pub fn stop(&self) {
        self.stopped.store(true, Ordering::Release);
        self.decisions.lock().clear();
        self.supplement.lock().take();
        self.wake.notify_one();
    }

    pub fn worktree(&self, run: String, index: i64) -> Result<PathBuf> {
        self.workers
            .lock()
            .get(&(run, index))
            .and_then(|w| w.root.clone())
            .ok_or_else(|| {
                self.lang
                    .tr(
                        "Рабочая копия больше недоступна",
                        "Working copy is no longer available",
                    )
                    .into()
            })
    }

    pub fn cancel_worker(&self, run: String, index: i64) -> Result<bool> {
        let control = self
            .workers
            .lock()
            .get(&(run, index))
            .map(|w| w.control.clone())
            .ok_or(
                self.lang
                    .tr("Исполнитель уже завершён", "Worker has already finished"),
            )?;
        Ok(control.request_cancel())
    }
}

impl PermissionPolicy for Dialogue {
    fn decide(&self, request: PermissionRequest) -> BoxFuture<'_, PermissionDecision> {
        Box::pin(async move {
            let allowed = match self.ask("permission", json!(request)).await {
                Ok(Value::Bool(true)) => true,
                Ok(Value::String(scope))
                    if matches!(scope.as_str(), "session" | "process" | "forever") =>
                {
                    let saved = self
                        .permissions
                        .as_ref()
                        .ok_or_else(|| {
                            self.lang
                                .tr(
                                    "Настройки прав недоступны",
                                    "Permission settings are unavailable",
                                )
                                .to_owned()
                        })
                        .and_then(|p| p.set_decision(&request.operation, "allow", &scope));
                    if let Err(reason) = saved {
                        return PermissionDecision {
                            allowed: false,
                            reason,
                        };
                    }
                    true
                }
                _ => false,
            };
            let reason = if allowed {
                String::new()
            } else {
                format!("User denied execution of '{}'", request.operation)
            };
            PermissionDecision { allowed, reason }
        })
    }
}

impl UserInteractionPort for Dialogue {
    fn poll(&self, request: PollRequest) -> BoxFuture<'_, Result<Vec<PollAnswer>>> {
        Box::pin(async move {
            let response = self.ask("poll", json!(request)).await?;
            let answers: Vec<Vec<String>> = serde_json::from_value(response).map_err(error)?;
            if request.steps.len() != answers.len() {
                return Err(self
                    .lang
                    .tr("Неполный ответ на опрос", "Incomplete poll response")
                    .into());
            }
            request
                .steps
                .into_iter()
                .zip(answers)
                .map(|(step, selections)| {
                    if (!step.multiple && selections.len() > 1)
                        || selections.iter().any(|s| s.trim().is_empty())
                        || selections
                            .iter()
                            .filter(|s| !step.options.contains(s))
                            .count()
                            > 1
                    {
                        return Err(self
                            .lang
                            .tr("Некорректный вариант ответа", "Invalid answer option")
                            .into());
                    }
                    Ok(PollAnswer {
                        question: step.question,
                        selections,
                    })
                })
                .collect()
        })
    }
}

fn dependency_indices(task: &SubagentTask) -> Vec<i64> {
    task.depends_on.iter().map(|number| number - 1).collect()
}

fn usage(sample: &JsonMap) -> Value {
    let (input, output) = usage_parts(Some(sample));
    json!({"input":input, "output":output, "cache":cache_read_part(Some(sample))})
}

pub(super) const PREVIEW_CHARS: usize = 24_000;

fn excerpt(text: &str, lang: Language) -> String {
    let mut chars = text.chars();
    let mut visible: String = chars.by_ref().take(PREVIEW_CHARS).collect();
    if chars.next().is_some() {
        visible.push_str(lang.tr("\n… Вывод сокращён", "\n… Output truncated"));
    }
    visible
}

fn file_name(path: &str, root: Option<&Path>) -> String {
    let path = Path::new(path);
    root.and_then(|r| path.strip_prefix(r).ok())
        .unwrap_or(path)
        .to_string_lossy()
        .replace(std::path::MAIN_SEPARATOR, "/")
}

fn tool(
    call: &ToolCall,
    subtitle: &str,
    result: Option<&ToolResult>,
    elapsed: f64,
    root: Option<&Path>,
    lang: Language,
) -> Value {
    let effect = result.and_then(|r| {
        r.effects.iter().find(|e| {
            matches!(e.kind.as_str(), "read" | "create" | "modify")
                && e.metadata.get("resource_type").and_then(Value::as_str) == Some("filesystem")
        })
    });
    let path = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .or_else(|| effect.map(|e| e.resource.as_str()))
        .map(|name| file_name(name, root));
    let line = result
        .and_then(|r| r.line_starts.as_ref()?.first().copied())
        .or_else(|| effect.and_then(|e| e.start))
        .or_else(|| {
            (call.tool_name == "read").then(|| {
                call.args
                    .get("offset")
                    .and_then(Value::as_i64)
                    .unwrap_or(0)
                    .saturating_add(1)
            })
        });
    let mut view = json!({"kind":"tool", "id":call.id, "name":call.tool_name, "subtitle":subtitle,
        "path":path, "line":line, "end":effect.and_then(|e| e.end), "isolated":root.is_some(),
        "command":call.args.get("command").or_else(|| call.args.get("pattern")).and_then(Value::as_str)
            .or_else(|| result.filter(|r| call.tool_name == "shell" && !r.command.is_empty()).map(|r| r.command.as_str())).map(|s| excerpt(s, lang))});
    if let Some(result) = result {
        view["kind"] = "result".into();
        view["status"] = result.status.clone().into();
        view["elapsed"] = elapsed.into();
        view["text"] = json!(result.output);
        view["artifacts"] = json!(result.artifacts);
        if call.tool_name == "shell" {
            view["exitCode"] = result.exit_code.into();
        }
        if let Some(changes) = &result.patch_changes {
            let mut lines = String::new();
            let mut count = 0;
            'changes: for change in changes {
                for (key, prefix) in [("old_lines", "-"), ("new_lines", "+")] {
                    for line in change
                        .get(key)
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .filter_map(Value::as_str)
                    {
                        lines.push_str(prefix);
                        lines.push_str(line);
                        lines.push('\n');
                        count += line.chars().count() + 2;
                        if count > PREVIEW_CHARS {
                            break 'changes;
                        }
                    }
                }
            }
            view["diff"] = excerpt(&lines, lang).into();
        }
    }
    if !call.args.is_empty() {
        if let Ok(args) = serde_json::to_string_pretty(&call.args) {
            view["args"] = excerpt(&args, lang).into();
        }
    }
    view
}

fn outcome(r: &SubagentResult, lang: Language) -> Value {
    let root = r.worktree_path.as_deref().map(Path::new);
    let files = r
        .files_changed
        .iter()
        .map(|name| file_name(name, root))
        .collect::<Vec<_>>();
    json!({
        "index":r.task_index, "state":r.status, "verdict":r.verdict, "elapsed":r.elapsed,
        "tokens":r.tokens, "branch":r.branch, "files":files, "iterations":r.iterations,
        "commit":r.commit_sha, "diffStat":r.diff_stat, "ranges":r.changed_ranges,
        "criteria":r.criterion_results, "error":r.error, "text":excerpt(&r.response,lang),
        "output":(!r.output.is_null()).then(|| excerpt(&r.output.to_string(),lang))
    })
}

impl EventSink for Dialogue {
    fn emit(&self, event: &AgentEvent) {
        use AgentEvent::*;
        let lang = self.lang;
        let value = match event {
            StreamChunkReceived(e) if matches!(e.kind.as_str(), "text" | "finish") => {
                json!({"kind":"stream","text":e.text})
            }
            StreamChunkReceived(e) if e.kind == "reasoning" => {
                json!({"kind":"reasoning","text":e.text})
            }
            StreamLifecycleEvent(e) if matches!(e.kind.as_str(), "started" | "restarted") => {
                json!({"kind":"stream","text":"","resetReasoning":true})
            }
            StreamLifecycleEvent(e) if e.kind == "preview_reset" => {
                json!({"kind":"stream","text":""})
            }
            ModelResponseReceived(e) => {
                json!({"kind":"message","text":e.text,"reasoning":e.reasoning})
            }
            RoundProgressEvent(e) if e.kind == "usage" => {
                json!({"kind":"usage", "usage":e.usage.as_ref().map(usage)})
            }
            RoundProgressEvent(e) if e.kind == "model" && !e.model.is_empty() => {
                json!({"kind":"model", "name":e.model, "provider":e.provider_id})
            }
            RoundProgressEvent(e) if e.kind == "stream" && !e.call.is_empty() => {
                json!({"kind":"preview", "name":e.call})
            }
            BackgroundJobEvent(e) if e.job.visible => {
                let j = &e.job;
                let status = if e.kind == "detached" && j.status == "running" {
                    "detached"
                } else {
                    &j.status
                };
                let mut view = json!({"kind":"job","id":j.id,"name":"shell","command":j.command,"status":status,
                    "exitCode":j.exit_code,"elapsed":(j.finished_at-j.started_at).max(0.)});
                if status != "running" {
                    view["text"] = json!(j.output);
                }
                view
            }
            ContextPruned(e) => {
                let text = match lang {
                    Language::Russian => format!(
                        "Контекст сокращён · {} блоков · {} знаков",
                        e.blocks, e.saved_chars
                    ),
                    Language::English => format!(
                        "Context pruned · {} blocks · {} characters",
                        e.blocks, e.saved_chars
                    ),
                };
                json!({"kind":"notice","text":text})
            }
            StatusChanged(e) => json!({"kind":"notice","text":e.message,"level":e.level}),
            AgentNotice(e) if e.code == "hook.prompt_blocked" => {
                json!({"kind":"notice","text":lang.tr("Хук заблокировал отправку запроса","A hook blocked the request"),"level":e.level})
            }
            ModelRetryScheduled(e) => {
                json!({"kind":"notice","text":format!("{} {} / {} · {}",lang.tr("Повтор","Retry"),e.attempt,e.total,e.error)})
            }
            PlanUpdated(e) => json!({"kind":"plan","plan":e.plan}),
            ToolStarted(e) => tool(&e.call, &e.subtitle, None, e.elapsed_seconds, None, lang),
            ToolFinished(e) => tool(
                &e.call,
                &e.subtitle,
                Some(&e.result),
                e.elapsed_seconds,
                None,
                lang,
            ),
            SubagentRunStarted(e) => {
                let mut workers = self.workers.lock();
                if let Some(control) = &e.run_control {
                    workers.insert(
                        (e.run_id.clone(), -1),
                        Worker {
                            control: control.clone(),
                            root: None,
                        },
                    );
                }
                for (i, c) in e.controls.iter().enumerate() {
                    workers.insert(
                        (e.run_id.clone(), i as i64),
                        Worker {
                            control: c.clone(),
                            root: None,
                        },
                    );
                }
                let tasks = e.tasks.iter().enumerate().map(|(i, task)| {
                    json!({
                        "index":i, "label":task.label, "role":task.role, "phase":task.phase,
                        "model":e.model_labels.get(i), "prompt":task.prompt, "depends":dependency_indices(task),
                        "acceptance":task.acceptance, "effort":task.effort, "canStop":i < e.controls.len()
                    })
                }).collect::<Vec<_>>();
                json!({"kind":"run","run":e.run_id,"name":e.name,"tasks":tasks,"canStop":e.run_control.is_some()})
            }
            WorkflowPhaseChanged(e) => {
                json!({"kind":"phase","run":e.run_id,"phase":e.name,"active":e.active})
            }
            SubagentWorkerRegistered(e) => {
                self.workers.lock().insert(
                    (e.run_id.clone(), e.index),
                    Worker {
                        control: e.control.clone(),
                        root: None,
                    },
                );
                json!({
                    "kind":"worker", "run":e.run_id, "index":e.index, "label":e.label,
                    "role":e.role, "phase":e.phase, "model":e.model_label, "prompt":e.prompt,
                    "depends":e.task.as_ref().map(dependency_indices), "canStop":true,
                    "acceptance":e.task.as_ref().map(|t| &t.acceptance), "effort":e.task.as_ref().map(|t| &t.effort)
                })
            }
            SubagentProgressEvent(e) => {
                let mut progress = json!({"kind":"progress", "run":e.run_id, "index":e.index,
                    "state":e.kind, "iteration":e.iteration, "model":e.model_label});
                match e.kind.as_str() {
                    "tool_started" | "tool_finished" => {
                        let Some(call) = &e.call else { return };
                        if let Some(w) = self.workers.lock().get_mut(&(e.run_id.clone(), e.index)) {
                            w.root.clone_from(&e.worktree);
                        }
                        progress["call"] = tool(
                            call,
                            "",
                            e.result.as_ref(),
                            e.elapsed,
                            e.worktree.as_deref(),
                            lang,
                        );
                    }
                    "usage" => progress["usage"] = json!(e.usage.as_ref().map(usage)),
                    "done" | "error" => {
                        progress["text"] = excerpt(&e.text, lang).into();
                        progress["elapsed"] = e.elapsed.into();
                    }
                    _ if !e.text.is_empty() || e.kind == "chunk" => {
                        progress["text"] = excerpt(&e.text, lang).into()
                    }
                    _ => {}
                }
                progress
            }
            SubagentRunFinished(e) => {
                self.workers.lock().retain(|(run, _), _| run != &e.run_id);
                let results = e
                    .results
                    .iter()
                    .map(|r| outcome(r, lang))
                    .collect::<Vec<_>>();
                json!({"kind":"finished","run":e.run_id,"state":e.status,"results":results,"text":e.error})
            }
            _ => return,
        };
        if self.send(value).is_err() {
            self.stop();
        }
    }
}
