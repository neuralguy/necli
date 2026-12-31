//! Compact, run-scoped status line. Slow Git reads never run on the UI thread.
use crate::{
    application::{providers::service::ProviderService, sessions::service::SharedSession},
    core::{
        model_mapper::truthy,
        models::{
            agent::ModelSelection,
            constants::DEFAULT_CONTEXT_LIMIT,
            providers::{ProviderCommand, ProviderView},
        },
        ports::{diagnostics::DiagnosticSink, settings::SettingsPort},
    },
    infrastructure::tools::shell_process::capture,
    interfaces::{
        cli::ui::{
            configuration::legacy_read::use_ui_settings,
            constants::{BAR_EMPTY_END, BAR_EMPTY_START, BAR_FILLED_END, BAR_FILLED_START},
            formatting::{format_tokens, progress_bar},
            provider_usage::format_provider_usage,
            rendering::strip_sgr,
            text_layout::visible_width,
        },
        shared::formatting::format_cost,
    },
};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    io::{self, Read},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{Arc, LazyLock, Mutex},
    time::{Duration, Instant},
};
#[derive(Default)]
struct Cache {
    values: HashMap<PathBuf, (Instant, String)>,
    refreshing: HashSet<PathBuf>,
}
static STATUS: LazyLock<Mutex<Cache>> = LazyLock::new(|| Mutex::new(Cache::default()));
pub type OnError = Arc<dyn Fn(&str, &io::Error) + Send + Sync>;
pub type GitStatusQuery = Arc<dyn Fn(&Path, Option<&OnError>) -> io::Result<String> + Send + Sync>;
pub fn visible_len(s: &str) -> usize {
    let mut plain = s.to_owned();
    for marker in [
        BAR_FILLED_START,
        BAR_FILLED_END,
        BAR_EMPTY_START,
        BAR_EMPTY_END,
    ] {
        plain = plain.replace(marker, "");
    }
    visible_width(&strip_sgr(&plain))
}
fn notify(on_error: Option<&OnError>, action: &str, err: &io::Error) {
    if let Some(f) = on_error {
        f(action, err)
    }
}
fn git_output(
    workdir: Option<&Path>,
    args: &[&str],
    operation: &str,
    on_error: Option<&OnError>,
) -> Option<String> {
    let mut cmd = Command::new("git");
    if let Some(path) = workdir {
        cmd.current_dir(path);
    }
    cmd.args(args).stdin(Stdio::null());
    match capture(&mut cmd, None, Duration::from_secs(2)) {
        Ok(out) if out.status.success() => Some(String::from_utf8_lossy(&out.stdout).into_owned()),
        Ok(_) => None,
        Err(e) => {
            notify(on_error, operation, &e);
            None
        }
    }
}
pub fn numstat(
    workdir: Option<&Path>,
    extra: &[&str],
    on_error: Option<&OnError>,
) -> Vec<(i64, i64)> {
    let mut args = vec!["diff", "--numstat"];
    args.extend(extra.iter().copied());
    let Some(text) = git_output(workdir, &args, "git_numstat", on_error) else {
        return vec![];
    };
    text.lines()
        .filter_map(|s| {
            let mut values = s.splitn(3, '\t');
            let added = values.next()?.parse().ok()?;
            let removed = values.next()?.parse().ok()?;
            values.next()?;
            Some((added, removed))
        })
        .collect()
}
pub fn count_file_lines(workdir: &Path, path: &str, on_error: Option<&OnError>) -> i64 {
    fn count(workdir: &Path, path: &str) -> io::Result<i64> {
        let path = workdir.join(path);
        // Git reports symlinks as untracked too. Do not follow an external
        // target, FIFO or device when collecting a status-line statistic.
        if !std::fs::symlink_metadata(&path)?.is_file() {
            return Ok(0);
        }
        let mut reader = std::fs::File::open(path)?;
        let mut buf = [0u8; 16384];
        let mut previous = None;
        let mut lines = 0i64;
        loop {
            let n = reader.read(&mut buf)?;
            if n == 0 {
                break;
            }
            for b in buf[..n].iter().copied() {
                if b == b'\r' || (b == b'\n' && previous != Some(b'\r')) {
                    lines += 1
                }
                previous = Some(b)
            }
        }
        Ok(lines + i64::from(previous.is_some_and(|b| !matches!(b, b'\r' | b'\n'))))
    }
    count(workdir, path).unwrap_or_else(|e| {
        notify(on_error, "git_untracked", &e);
        0
    })
}
pub fn query_git(workdir: Option<&Path>, on_error: Option<&OnError>) -> String {
    let Some(raw) = git_output(
        workdir,
        &["status", "--porcelain", "-b"],
        "git_status",
        on_error,
    ) else {
        return String::new();
    };
    let mut lines = raw.lines();
    let Some(branch) = lines
        .next()
        .and_then(|s| s.strip_prefix("## "))
        .and_then(|s| s.split("...").next())
    else {
        return String::new();
    };
    let (mut added, mut deleted, mut modified) = (0, 0, 0);
    for (a, d) in
        numstat(workdir, &[], on_error)
            .into_iter()
            .chain(numstat(workdir, &["--cached"], on_error))
    {
        let common = a.min(d);
        added += a - common;
        deleted += d - common;
        modified += common;
    }
    if let Some(dir) = workdir {
        for path in lines.filter_map(|s| s.strip_prefix("?? ")) {
            added += count_file_lines(dir, path, on_error)
        }
    }
    let mut out = branch.to_owned();
    for (mark, n) in [('+', added), ('~', modified), ('-', deleted)] {
        if n != 0 {
            out += &format!(" {mark}{n}")
        }
    }
    out
}
struct Refresh(PathBuf);
impl Drop for Refresh {
    fn drop(&mut self) {
        STATUS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .refreshing
            .remove(&self.0);
    }
}
fn refresh_git_cache(key: PathBuf, on_error: Option<OnError>, query: GitStatusQuery) {
    let _guard = Refresh(key.clone());
    let status = query(&key, on_error.as_ref()).unwrap_or_else(|error| {
        notify(on_error.as_ref(), "git_refresh", &error);
        String::new()
    });
    let mut cache = STATUS.lock().unwrap_or_else(|e| e.into_inner());
    cache.values.insert(key.clone(), (Instant::now(), status));
    while cache.values.len() > 64 {
        let Some(oldest) = cache
            .values
            .iter()
            .filter(|(p, _)| *p != &key)
            .min_by_key(|(_, v)| v.0)
            .map(|(p, _)| p.clone())
        else {
            break;
        };
        cache.values.remove(&oldest);
    }
}
pub fn git_section(workdir: Option<&str>, on_error: Option<OnError>) -> String {
    git_section_with_query(
        workdir,
        on_error,
        Arc::new(|path, errors| Ok(query_git(Some(path), errors))),
    )
}

pub fn git_section_with_query(
    workdir: Option<&str>,
    on_error: Option<OnError>,
    query: GitStatusQuery,
) -> String {
    let dir = workdir.filter(|s| !s.is_empty()).unwrap_or(".");
    let key = match std::path::absolute(dir) {
        Ok(path) => path,
        Err(e) => {
            notify(on_error.as_ref(), "git_refresh", &e);
            return String::new();
        }
    };
    let stale = {
        let mut cache = STATUS.lock().unwrap_or_else(|e| e.into_inner());
        let previous = cache.values.get(&key);
        if let Some((when, value)) =
            previous.filter(|(when, _)| when.elapsed() < Duration::from_secs(2))
        {
            let _ = when;
            return value.clone();
        }
        let stale = previous.map(|(_, s)| s.clone()).unwrap_or_default();
        if !cache.refreshing.insert(key.clone()) {
            return stale;
        }
        stale
    };
    let other = key.clone();
    let sink = on_error.clone();
    if let Err(e) = std::thread::Builder::new()
        .name("git-status".into())
        .spawn(move || refresh_git_cache(other, sink, query))
    {
        STATUS
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .refreshing
            .remove(&key);
        notify(on_error.as_ref(), "git_refresh", &e)
    }
    stale
}
/// Bind display state to the same frontend run and active session as the
/// command. Callers can supply terminal width explicitly for resize and tests.
pub struct StatusState<'a> {
    pub session: &'a SharedSession,
    pub settings: Arc<dyn SettingsPort>,
    pub providers: &'a ProviderService,
    pub diagnostics: Arc<dyn DiagnosticSink>,
    pub cur_model: &'a str,
    pub workdir: Option<&'a str>,
    pub routed_provider: Option<&'a (Option<SharedSession>, String, String)>,
    pub context_ratio: Option<&'a dyn Fn(f64)>,
    pub columns: Option<usize>,
}
fn balance_text(v: &Value) -> String {
    v.as_f64().map(|v| format!("{v:.2}$")).unwrap_or_default()
}
fn quota(providers: &ProviderService, id: &str) -> String {
    let usage = providers.usage(id);
    if usage.provider_id != id {
        return "—".into();
    }
    format_provider_usage(Some(&usage.values)).unwrap_or_else(|_| "—".into())
}

fn router_allowance(
    state: &StatusState<'_>,
    api: &str,
    model: &str,
    routed_model: Option<&str>,
) -> Result<String, String> {
    let definition = state
        .providers
        .routers()
        .into_iter()
        .find(|r| r.get("id").and_then(Value::as_str) == Some(model));
    let monetary = || {
        state
            .providers
            .execute(ProviderCommand {
                provider_id: model.into(),
                action: "router_balance".into(),
                ..Default::default()
            })
            .map(|amount| balance_text(&amount))
    };
    // Custom composites can expose an aggregate balance without being
    // registered as a built-in router. Keep their existing balance contract.
    if api != "routers" && definition.is_none() && state.routed_provider.is_none() {
        return monetary();
    }
    let routes = definition
        .and_then(|mut router| router.shift_remove("routes"))
        .and_then(|routes| match routes {
            Value::Array(items) => Some(items),
            _ => None,
        })
        .unwrap_or_default();
    let account_quota = |id: &str, account: &ProviderView| {
        if account.enabled && account.authenticated {
            quota(state.providers, id)
        } else {
            "—".into()
        }
    };
    let winner = state
        .routed_provider
        .filter(|(owner, router, _)| {
            owner
                .as_ref()
                .is_some_and(|s| Arc::ptr_eq(s, state.session))
                && router == model
        })
        .map(|(_, _, id)| id.as_str())
        .filter(|id| {
            routes.iter().any(|route| {
                route["provider_id"].as_str() == Some(id)
                    && routed_model.is_none_or(|model| route["model_id"].as_str() == Some(model))
            })
        });
    if let Some(id) = winner {
        if let Some(account) = state.providers.get_provider(id).filter(|p| p.enabled) {
            return if account.descriptor.capabilities.usage_reporting {
                Ok(account_quota(id, &account))
            } else if account.descriptor.capabilities.composite {
                Ok("—".into())
            } else {
                monetary()
            };
        }
        // A removed, disabled or unreadable winner is not proof of another route.
        return Ok("—".into());
    }
    // Multiple configured models on the same account have the same limits.
    // Before a winner exists, a single eligible account is the only safe
    // subscription fallback. Never pick an arbitrary candidate in a router.
    let mut seen = HashSet::new();
    let mut count = 0;
    let mut subscription = None;
    for route in &routes {
        let Some(id) = route["provider_id"].as_str().filter(|id| seen.insert(*id)) else {
            continue;
        };
        let Some(account) = state.providers.get_provider(id) else {
            return Ok("—".into());
        };
        if !account.enabled || account.descriptor.capabilities.composite {
            continue;
        }
        count += 1;
        if account.descriptor.capabilities.usage_reporting {
            subscription = Some((id, account));
        }
    }
    if let Some((id, account)) = subscription {
        return Ok(if count == 1 {
            account_quota(id, &account)
        } else {
            "—".into()
        });
    }
    if count == 0 {
        Ok("—".into())
    } else {
        monetary()
    }
}

pub fn build_status_line(state: &StatusState<'_>, extra: &str) -> Result<String, String> {
    build_status_line_inner(state, extra, None, None)
}

pub(crate) fn build_status_line_for_selection(
    state: &StatusState<'_>,
    extra: &str,
    selection: &ModelSelection,
    routed_model: Option<&str>,
) -> Result<String, String> {
    build_status_line_inner(state, extra, Some(selection), routed_model)
}

fn build_status_line_inner(
    state: &StatusState<'_>,
    extra: &str,
    selection: Option<&ModelSelection>,
    routed_model: Option<&str>,
) -> Result<String, String> {
    let (count, cache, input, output, context, sub_cache, sub_in, sub_out, sub_cost, cost) = {
        let session = state.session.lock();
        (
            session.message_count(),
            session.cache_read_tokens(),
            session.input_tokens()?,
            session.output_tokens(),
            session.context_tokens()?,
            session.subagent_cache_read_tokens,
            session.subagent_input_tokens,
            session.subagent_output_tokens,
            session.subagent_cost(),
            session.agent_cost_estimate()?,
        )
    };
    let symbol = |k: &str| {
        state
            .settings
            .get(k, json!(""))
            .as_str()
            .unwrap_or("")
            .to_owned()
    };
    let enabled = |key: &str| {
        truthy(
            &state
                .settings
                .get(&format!("statusline.{key}"), json!(true)),
        )
    };
    let api = selection.map_or_else(|| symbol("active_api"), |s| s.provider_id.clone());
    let model = selection.map_or_else(|| symbol("active_api_model"), |s| s.model_id.clone());
    let provider = if api.is_empty() {
        None
    } else {
        state.providers.get_provider(&api)
    };
    let limit = provider
        .as_ref()
        .and_then(|p| p.models.iter().find(|m| m.model_id == model))
        .map(|m| m.context_window)
        .filter(|w| *w != 0)
        .unwrap_or(DEFAULT_CONTEXT_LIMIT)
        .max(1);
    if let Some(hook) = state.context_ratio {
        hook(context as f64 / limit as f64)
    }
    if !enabled("enabled") {
        return Ok(String::new());
    }
    let separator = symbol("symbols.separator");
    let balance = if let Some(p) = provider.as_ref().filter(|_| enabled("balance")) {
        if p.descriptor.capabilities.usage_reporting {
            if p.enabled && p.authenticated {
                quota(state.providers, &api)
            } else {
                String::new()
            }
        } else if p.descriptor.capabilities.composite {
            router_allowance(state, &api, &model, routed_model)?
        } else {
            balance_text(
                &state
                    .providers
                    .usage(&api)
                    .values
                    .get("balance")
                    .cloned()
                    .unwrap_or_default(),
            )
        }
    } else {
        String::new()
    };
    let mut provider_parts = vec![];
    if !api.is_empty() && api != "routers" && enabled("provider") {
        provider_parts.push(api.as_str())
    }
    let missing_model;
    let model_label = if state.cur_model.is_empty() {
        missing_model =
            crate::interfaces::shared::localization::Localization::new(state.settings.as_ref())
                .t("status.no_model", &Default::default())?;
        missing_model.as_str()
    } else {
        state.cur_model
    };
    if enabled("model") {
        provider_parts.push(model_label)
    }
    if !balance.is_empty() {
        provider_parts.push(&balance)
    }
    let mut label = provider_parts.join(&separator);
    let connected = selection.is_none_or(|s| !s.provider_id.is_empty() && !s.model_id.is_empty());
    let context_text = if connected && enabled("context") {
        let bar = use_ui_settings(state.settings.clone(), || {
            progress_bar(context, limit, None)
        })?;
        format!("{bar} {}/{}", format_tokens(context), format_tokens(limit))
    } else {
        String::new()
    };
    let messages = if count > 0 && enabled("messages") {
        format!("🗩 {count}")
    } else {
        String::new()
    };
    let usage_text = |prefix: &str, cached: i64, entered: i64, produced: i64, cost: Option<f64>| {
        let estimate = cost.map_or_else(
            || "—".into(),
            |cost| format!("{}{}", symbol("symbols.estimate"), format_cost(cost)),
        );
        format!(
            "{prefix} {}{} {}{} {}{} {estimate}",
            symbol("symbols.cache_tokens"),
            format_tokens(cached),
            symbol("symbols.input_tokens"),
            format_tokens(entered - cached),
            symbol("symbols.output_tokens"),
            format_tokens(produced)
        )
    };
    let main = if count > 0 && enabled("main_usage") {
        usage_text("main", cache, input, output, cost)
    } else {
        String::new()
    };
    let sub = if enabled("subagent_usage") && (sub_cache != 0 || sub_in != 0 || sub_out != 0) {
        usage_text("sub", sub_cache, sub_in, sub_out, Some(sub_cost))
    } else {
        String::new()
    };
    let extra = if enabled("queue") { extra } else { "" };
    let width = state.columns.unwrap_or_else(|| {
        crossterm::terminal::size()
            .map(|s| s.0 as usize)
            .unwrap_or(80)
    });
    let budget = width.saturating_sub(visible_width(&symbol("symbols.status_prefix")) + 4);
    let render = |parts: &[&str], extra: &str, git: &str, provider: &str| {
        let mut fields = vec![];
        if !provider.is_empty() {
            fields.push(format!("[{provider}]"))
        }
        if !parts.is_empty() {
            fields.push(format!("[{}]", parts.join(&separator)))
        }
        if !git.is_empty() {
            fields.push(format!("[{git}]"))
        }
        if !extra.is_empty() {
            fields.push(extra.into())
        }
        fields.join(&separator)
    };
    let mut git = String::new();
    if enabled("git") {
        let sink = state.diagnostics.clone();
        let callback: OnError = Arc::new(move |operation, error| {
            let values = json!({"operation":operation,"error":error.to_string(),"error_type":if error.kind()==io::ErrorKind::TimedOut{"TimeoutExpired"}else{"OSError"}});
            sink.record(
                "debug",
                "terminal.git_status_failed",
                &format!("Git status {operation} failed"),
                values.as_object().unwrap(),
            );
        });
        git = git_section(state.workdir, Some(callback));
    }
    let mut fields = [
        messages.as_str(),
        main.as_str(),
        sub.as_str(),
        context_text.as_str(),
    ]
    .into_iter()
    .filter(|s| !s.is_empty())
    .collect::<Vec<_>>();
    let mut line = render(&fields, extra, &git, &label);
    for item in [&messages, &main, &sub] {
        if visible_len(&line) <= budget {
            break;
        }
        if let Some(i) = fields.iter().position(|s| *s == item.as_str()) {
            fields.remove(i);
            line = render(&fields, extra, &git, &label)
        }
    }
    if visible_len(&line) > budget && !git.is_empty() {
        line = render(&fields, extra, "", &label)
    }
    if visible_len(&line) > budget {
        if enabled("model") {
            label = [model_label, balance.as_str()]
                .into_iter()
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(&separator)
        }
        let context = if context_text.is_empty() {
            Vec::new()
        } else {
            vec![context_text.as_str()]
        };
        line = render(&context, "", "", &label)
    }
    Ok(line)
}
