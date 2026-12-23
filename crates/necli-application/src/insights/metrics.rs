use super::sessions::{call_names, LoadedSession};
use crate::{
    application::splitlines,
    core::{model_mapper::value_text, models::primitives::JsonMap},
};
use chrono::{DateTime, Timelike};
use indexmap::{IndexMap, IndexSet};
use serde_json::{json, Value};
use std::{
    cmp::Reverse,
    collections::{BTreeMap, HashSet},
};

/// Absent counters provide no sample. Corrupt counters must not silently
/// become zeros, inflate the coverage or overflow the resulting dashboard.
fn counter(m: &JsonMap, key: &str) -> Result<Option<i64>, String> {
    m.get(key)
        .map(|value| {
            value
                .as_i64()
                .filter(|&n| n >= 0)
                .ok_or_else(|| format!("invalid insights counter: {key}"))
        })
        .transpose()
}
fn checked_total(total: i64, value: i64) -> Result<i64, String> {
    total
        .checked_add(value)
        .ok_or_else(|| "insights counter overflow".into())
}
fn uncached(input: i64, cached: Option<i64>) -> Result<i64, String> {
    let remaining = input - cached.unwrap_or_default();
    if remaining < 0 {
        return Err("insights cache count exceeds input tokens".into());
    }
    Ok(remaining)
}
fn checked_duration(total: f64, elapsed: f64) -> Result<f64, String> {
    let next = total + elapsed;
    if elapsed < 0. || !next.is_finite() {
        return Err("invalid insights duration".into());
    }
    Ok(next)
}
fn add(map: &mut IndexMap<String, i64>, key: String) {
    *map.entry(key).or_default() += 1;
}
fn rank(map: IndexMap<String, i64>) -> Vec<(String, i64)> {
    let mut values: Vec<_> = map.into_iter().collect();
    values.sort_by_key(|(_, n)| Reverse(*n));
    values
}
fn round_1(value: f64) -> Value {
    format!("{value:.1}").parse::<f64>().unwrap().into()
}
fn summarize<T: Copy + Into<Value>>(values: &[T], total: T, number: fn(T) -> f64) -> Value {
    let n = values.len();
    if n == 0 {
        return json!([0, null, null, null, null, null]);
    }
    let sum = total.into();
    let mean = match sum.as_i64() {
        Some(s) if s % n as i64 == 0 => json!(s / n as i64),
        _ => json!(number(total) / n as f64),
    };
    let median = if n % 2 == 1 {
        values[n / 2].into()
    } else {
        number(values[n / 2 - 1])
            .midpoint(number(values[n / 2]))
            .into()
    };
    Value::Array(vec![
        n.into(),
        sum,
        mean,
        median,
        values[0].into(),
        values[n - 1].into(),
    ])
}
pub fn collect_metrics(loaded: &[LoadedSession]) -> Result<JsonMap, String> {
    let (mut total_user, mut total_assistant, mut total_tool_results) = (0i64, 0i64, 0i64);
    let mut tool_counts = IndexMap::new();
    let mut errors = IndexMap::new();
    let mut error_hits = 0i64;
    let mut active_days = HashSet::new();
    let (mut first, mut last): (Option<f64>, Option<f64>) = (None, None);
    let mut user_characters = 0u128;
    let mut hours = [0i64; 24];
    let mut spans = Vec::new();
    let mut distribution = [0usize; 5];
    let mut daily: BTreeMap<String, [i64; 3]> = BTreeMap::new();
    let mut directories: IndexMap<String, [i64; 4]> = IndexMap::new();
    let mut models = IndexMap::new();
    let mut durations = Vec::new();
    let mut samples: IndexMap<_, Vec<i64>> = [
        "messages",
        "requests",
        "tools",
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
    ]
    .into_iter()
    .map(|k| (k, vec![]))
    .collect();
    let (mut subagent_input, mut subagent_output, mut delegation_sessions, mut subagent_coverage) =
        (0i64, 0i64, 0i64, 0i64);
    for item in loaded {
        let (mut start, mut end): (Option<f64>, Option<f64>) = (None, None);
        let (mut n_user, mut n_tools, mut requests) = (0i64, 0i64, 0i64);
        let (mut duration, mut has_duration, mut delegated) = (0., false, false);
        let mut session_days = HashSet::new();
        let meta = &item.meta;
        let mut session_models: IndexSet<String> = meta
            .get("models")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .map(value_text)
            .collect();
        for m in &item.session.messages {
            let t = m.timestamp;
            if t != 0. {
                if !t.is_finite() {
                    return Err("timestamp out of range".into());
                }
                first = Some(first.map_or(t, |x| x.min(t)));
                last = Some(last.map_or(t, |x| x.max(t)));
                start = Some(start.map_or(t, |x| x.min(t)));
                end = Some(end.map_or(t, |x| x.max(t)));
                let dt = DateTime::from_timestamp_micros((t * 1_000_000.).round_ties_even() as i64)
                    .ok_or("timestamp out of range")?;
                let date = dt.date_naive().to_string();
                active_days.insert(date.clone());
                let day = daily.entry(date.clone()).or_default();
                if session_days.insert(date) {
                    day[1] += 1
                }
                if m.role == "user" {
                    day[0] += 1;
                    hours[dt.hour() as usize] += 1
                }
                if m.role == "assistant" {
                    if let Some(usage) = &m.usage {
                        for key in ["input", "output"] {
                            if let Some(n) = counter(usage, key)? {
                                day[2] = checked_total(day[2], n)?;
                            }
                        }
                    }
                }
            }
            match m.role.as_str() {
                "user" => {
                    total_user += 1;
                    n_user += 1;
                    user_characters += m.content()?.chars().count() as u128;
                }
                "assistant" => {
                    total_assistant += 1;
                    requests += 1;
                    if !m.model.is_empty() {
                        session_models.insert(m.model.clone());
                    }
                    if let Some(elapsed) = m.duration {
                        duration = checked_duration(duration, elapsed)?;
                        has_duration = true
                    }
                }
                "tool_call" => {
                    for name in call_names(m)? {
                        if name == "subagent" {
                            delegated = true
                        }
                        add(&mut tool_counts, name);
                        n_tools += 1;
                    }
                }
                "tool_result" => {
                    total_tool_results += 1;
                    for line in splitlines(&m.content()?) {
                        let line = line.to_lowercase();
                        let kind = if line.contains("traceback") {
                            "Traceback"
                        } else if line.contains("command not found")
                            || line.contains("no such file")
                        {
                            "Command/File not found"
                        } else if line.contains("permission denied") {
                            "Permission denied"
                        } else if line.contains("not found") {
                            "Not found"
                        } else if line.contains("error") || line.contains('✗') {
                            "Other error"
                        } else {
                            continue;
                        };
                        add(&mut errors, kind.into());
                        error_hits += 1;
                    }
                }
                _ => {}
            }
        }
        distribution[match n_user {
            0 => 0,
            1 => 1,
            2..=5 => 2,
            6..=20 => 3,
            _ => 4,
        }] += 1;
        samples["messages"].push(n_user);
        samples["requests"].push(requests);
        samples["tools"].push(n_tools);
        if has_duration {
            durations.push(duration)
        }
        let input = counter(meta, "input_tokens")?;
        let output = counter(meta, "output_tokens")?;
        let cached = counter(meta, "cache_read_tokens")?;
        if let Some(n) = input {
            samples["input_tokens"].push(uncached(n, cached)?);
        }
        samples["output_tokens"].extend(output);
        samples["cache_read_tokens"].extend(cached);
        let directory = meta
            .get("working_dir")
            .and_then(Value::as_str)
            .unwrap_or_default();
        let row = directories.entry(directory.into()).or_default();
        row[0] += 1;
        row[1] += n_user;
        if let (Some(input), Some(output)) = (input, output) {
            row[2] = checked_total(row[2], checked_total(input, output)?)?;
            row[3] += 1
        }
        for model in session_models {
            add(&mut models, model)
        }
        let sub_input = counter(meta, "subagent_input_tokens")?;
        let sub_output = counter(meta, "subagent_output_tokens")?;
        let sub_cached = counter(meta, "subagent_cache_read_tokens")?;
        if let Some(n) = sub_input {
            subagent_input = checked_total(subagent_input, uncached(n, sub_cached)?)?;
        }
        if let Some(n) = sub_output {
            subagent_output = checked_total(subagent_output, n)?;
        }
        if sub_input.is_some() && sub_output.is_some() {
            subagent_coverage += 1
        }
        if delegated {
            delegation_sessions += 1
        }
        if let (Some(a), Some(b)) = (start, end) {
            spans.push((a, b))
        }
    }
    let span_days = first
        .zip(last)
        .map_or(0, |(a, b)| ((b - a) / 86400.).floor() as i64 + 1);
    spans.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.total_cmp(&b.1)));
    let mut overlaps = 0;
    if let Some((_, mut latest)) = spans.first().copied() {
        for &(start, end) in &spans[1..] {
            if start <= latest {
                overlaps += 1
            }
            latest = latest.max(end)
        }
    }
    let top_tools = rank(tool_counts);
    let top_errors = rank(errors);
    let avg_len = if total_user == 0 {
        0
    } else {
        (user_characters as f64 / total_user as f64).round_ties_even() as i64
    };
    let avg_size = if loaded.is_empty() {
        json!(0)
    } else {
        round_1(total_user as f64 / loaded.len() as f64)
    };
    let per_day = if active_days.is_empty() {
        json!(0)
    } else {
        round_1(total_user as f64 / active_days.len() as f64)
    };
    let time_of_day = [
        ("Morning (6-12)", 6..12),
        ("Afternoon (12-18)", 12..18),
        ("Evening (18-24)", 18..24),
        ("Night (0-6)", 0..6),
    ]
    .map(|(label, range)| (label, hours[range].iter().sum::<i64>()));
    let mut metrics = JsonMap::new();
    for (key, mut values) in samples {
        let sum = values.iter().copied().try_fold(0, checked_total)?;
        values.sort_unstable();
        metrics.insert(key.into(), summarize(&values, sum, |n| n as f64));
    }
    let elapsed = durations.iter().copied().try_fold(0., checked_duration)?;
    durations.sort_unstable_by(f64::total_cmp);
    metrics.insert("duration".into(), summarize(&durations, elapsed, |s| s));
    let mut directories = directories.into_iter().collect::<Vec<_>>();
    directories.sort_by_key(|(_, row)| Reverse(row[0]));
    let directories = directories
        .into_iter()
        .map(|(k, [n, m, t, c])| json!([k, n, m, t, c]))
        .collect::<Vec<_>>();
    let daily = daily
        .into_iter()
        .map(|(date, [n, m, t])| json!([date, n, m, t]))
        .collect::<Vec<_>>();
    let tool_counts: JsonMap = top_tools
        .iter()
        .map(|(k, n)| (k.clone(), json!(n)))
        .collect();
    Ok(json!({
        "daily":daily,"directories":directories,"models":rank(models),"session_metrics":metrics,
        "distribution":distribution,"delegation_sessions":delegation_sessions,"subagent_input":subagent_input,"subagent_output":subagent_output,"subagent_coverage":subagent_coverage,
        "total_sessions":loaded.len(),"total_user":total_user,"total_assistant":total_assistant,"total_tool_results":total_tool_results,
        "total_tool_calls":top_tools.iter().map(|(_,n)|*n).sum::<i64>(),"tool_counts":tool_counts,"top_tools":&top_tools[..top_tools.len().min(10)],
        "error_kinds":&top_errors[..top_errors.len().min(8)],"error_hits":error_hits,"active_days":active_days.len(),"span_days":span_days,"avg_user_len":avg_len,
        "avg_session_size":avg_size,"msgs_per_day":per_day,"overlap_events":overlaps,"time_of_day":time_of_day,"first_ts":first,"last_ts":last
    }).as_object().unwrap().clone())
}
