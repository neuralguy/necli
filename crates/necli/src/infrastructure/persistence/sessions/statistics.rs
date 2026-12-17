//! Fold current summaries and legacy histories into the same statistics view.
use super::{
    _load_from_dir, _read_archive, _summary_needs_history, arr, err, float, journal_events,
    list_dirs, lock_journal, now, number, read_events, read_json, recover_history, text, truthy,
    unapplied_progress, CompressionRecord, JsonMap, JsonSessionRepository, Result,
};
use crate::{
    core::models::{
        agent::TokenUsage,
        usage::{cache_cost_params, input_cost_with_cache, int_value, CacheCostParams},
    },
    infrastructure::providers::model_catalog as app_models,
};
use indexmap::{IndexMap, IndexSet};
use serde::Serialize;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    path::Path,
};

pub(super) type Prices = HashMap<String, (f64, f64)>;

fn pricing(prices: &mut Prices, model: &str) -> (f64, f64) {
    *prices
        .entry(model.to_owned())
        .or_insert_with(|| app_models::get_pricing(model, &[]))
}
fn model_cost(model: &str, mdata: &Value, prices: &mut Prices) -> f64 {
    // Recorded costs already include cache writes, per-call rates and any
    // discounts. A current model price cannot reconstruct those details.
    let recorded = |field: &str| {
        mdata
            .get(field)?
            .as_f64()
            .filter(|n| n.is_finite() && *n >= 0.0)
    };
    let input_cost = recorded("input_cost");
    let output_cost = recorded("output_cost");
    if let (Some(input), Some(output)) = (input_cost, output_cost) {
        if (input + output).is_finite() {
            return input + output;
        }
    }
    // Older rows can omit one or both charges. A real zero means free.
    let (price_in, price_out) = pricing(prices, model);
    let input = float(&mdata["input_tokens"]);
    let output = float(&mdata["output_tokens"]);
    let cache_read = input.min(float(&mdata["cache_read_tokens"]).max(0.0));
    let cache_billed = float(&mdata["cache_read_billed_tokens"]).max(0.0);
    let estimated_input = (input - cache_read + cache_billed) * price_in / 1_000_000.0;
    let estimated_output = output * price_out / 1_000_000.0;
    let total = input_cost.unwrap_or(estimated_input) + output_cost.unwrap_or(estimated_output);
    if total.is_finite() {
        total
    } else {
        estimated_input + estimated_output
    }
}
/// Legacy rows may lack individual counters. Sessions normalize those to zero.
pub(super) fn counters(tokens: &Value) -> TokenUsage {
    TokenUsage {
        input_tokens: number(&tokens["input_tokens"]),
        output_tokens: number(&tokens["output_tokens"]),
        cache_read_tokens: number(&tokens["cache_read_tokens"]),
    }
}

pub(super) fn journal_usage(
    events: &[Value],
    position: i64,
    since: f64,
    usage: &mut JsonMap,
    mut recorded_runs: Option<&mut HashSet<String>>,
) -> Result<TokenUsage> {
    let mut total = TokenUsage::default();
    for event in unapplied_progress(events, position) {
        if event["kind"] != "subagent_usage" {
            continue;
        }
        if let Some(recorded) = recorded_runs.as_mut() {
            recorded.insert(text(&event["run_id"]).to_string());
        }
        if float(&event["timestamp"]) < since {
            continue;
        }
        let delta = counters(&event["usage"]);
        total = total
            .checked_add(&delta)
            .ok_or("journal token count exceeds supported range")?;
        let model = text(&event["model"]);
        if !model.is_empty() {
            delta.accumulate_for(usage, model)?;
        }
    }
    Ok(total)
}
fn history_usage(data: &Value, since: f64, events: &[Value]) -> Result<JsonMap> {
    let mut usage = JsonMap::new();
    let mut recorded = HashSet::new();
    for worker in arr(&data["subagent_activity"]) {
        let Some(samples) = worker.get("usage_samples") else {
            continue;
        };
        recorded.insert(text(&worker["run_id"]).to_string());
        for sample in arr(samples) {
            let model = text(&sample[1]);
            if float(&sample[0]) >= since && !model.is_empty() {
                counters(&sample[2]).accumulate_for(&mut usage, model)?;
            }
        }
    }
    journal_usage(
        events,
        number(&data["journal_position"]),
        since,
        &mut usage,
        Some(&mut recorded),
    )?;
    for run in arr(&data["subagent_runs"]) {
        if !run.is_object()
            || recorded.contains(text(&run["run_id"]))
            || since != 0.0 && float(&run["created_at"]) < since
        {
            continue;
        }
        for buffer in arr(&run["buffers"]) {
            let model = text(&buffer["model_label"]);
            if !model.is_empty() {
                counters(buffer).accumulate_for(&mut usage, model)?;
            }
        }
    }
    Ok(usage)
}
fn legacy_subagent_usage(directory: &Path, data: &Value) -> Result<JsonMap> {
    let has_usage = [
        "subagent_input_tokens",
        "subagent_output_tokens",
        "subagent_cache_read_tokens",
    ]
    .iter()
    .any(|&field| truthy(&data[field]));
    if !has_usage {
        return Ok(JsonMap::new());
    }
    let path = directory.join("history.json");
    match read_json(&path) {
        Ok(history) if history.is_object() => history_usage(&history, 0.0, &[]),
        _ => {
            log::debug!("statistics: subagent usage parse {} failed", path.display());
            Ok(JsonMap::new())
        }
    }
}
fn worker_cost(tokens: &Value, prices: (f64, f64)) -> f64 {
    input_cost_with_cache(
        number(&tokens["input_tokens"]),
        prices.0,
        CacheCostParams {
            cache_read_tokens: number(&tokens["cache_read_tokens"]),
            ..Default::default()
        },
    ) + float(&tokens["output_tokens"]) * prices.1 / 1_000_000.0
}
pub(super) fn worker_usage_cost(usage: &JsonMap, prices: &mut Prices) -> f64 {
    usage
        .iter()
        .map(|(model, tokens)| worker_cost(tokens, pricing(prices, model)))
        .sum()
}
fn compressed_cost(data: &Value) -> f64 {
    float(&data["compressed_stats"]["total_cost"])
}

pub(super) fn summary_cost(data: &Value, prices: &mut Prices) -> f64 {
    let Some(cbm) = data["cost_by_model"]
        .as_object()
        .filter(|obj| !obj.is_empty())
    else {
        return float(&data["total_cost"]);
    };
    let mut total = compressed_cost(data);
    if let Some(usage) = data["subagent_usage"].as_object() {
        total += worker_usage_cost(usage, prices)
    }
    for (model, tokens) in cbm {
        if !matches!(model.as_str(), "unknown" | "") {
            total += model_cost(model, tokens, prices)
        }
    }
    total
}

/// The wire shape is built only after a complete, checked reduction.
/// Per-model charges are a subset of the session total: old compressed
/// turns and calls with no model label must not be attributed to a model.
#[derive(Default, Serialize)]
struct Charges {
    #[serde(flatten)]
    tokens: TokenUsage,
    cost: f64,
}

impl Charges {
    fn add(&mut self, tokens: &TokenUsage, cost: f64) -> Result<()> {
        let next = self
            .tokens
            .checked_add(tokens)
            .ok_or("statistics token count exceeds supported range")?;
        let amount = self.cost + cost;
        if !amount.is_finite() {
            return Err("statistics cost exceeds supported range".into());
        }
        self.tokens = next;
        self.cost = amount;
        Ok(())
    }
}

#[derive(Default, Serialize)]
struct ModelStatistics {
    sessions: i64,
    messages: i64,
    #[serde(flatten)]
    charges: Charges,
}

#[derive(Default)]
struct Statistics {
    sessions: i64,
    messages: i64,
    total: Charges,
    subagent: Charges,
    by_model: IndexMap<String, ModelStatistics>,
    subagents_by_model: IndexMap<String, Charges>,
}

fn increase(value: &mut i64, by: i64) -> Result<()> {
    *value = value
        .checked_add(by)
        .ok_or("statistics counter exceeds supported range")?;
    Ok(())
}

impl Statistics {
    fn record_session(
        &mut self,
        models: &IndexSet<String>,
        last: &str,
        messages: i64,
    ) -> Result<()> {
        increase(&mut self.sessions, 1)?;
        increase(&mut self.messages, messages)?;
        let known = models.contains(last);
        for (i, model) in models.iter().enumerate() {
            let row = self
                .by_model
                .get_mut(model)
                .ok_or("missing model statistics")?;
            increase(&mut row.sessions, 1)?;
            let n = if known {
                if model == last {
                    messages
                } else {
                    0
                }
            } else {
                // Older summaries without a last model distribute turns
                // evenly. Keep the remainder in deterministic model order.
                let count = models.len() as i64;
                messages / count + i64::from((i as i64) < messages % count)
            };
            increase(&mut row.messages, n)?;
        }
        Ok(())
    }

    fn record_model(&mut self, model: &str, tokens: &TokenUsage, cost: f64) -> Result<()> {
        self.by_model
            .entry(model.to_owned())
            .or_default()
            .charges
            .add(tokens, cost)
    }

    fn record_workers(&mut self, usage: &JsonMap, prices: &mut Prices) -> Result<()> {
        for (model, row) in usage {
            if matches!(model.as_str(), "unknown" | "") {
                continue;
            }
            let tokens = counters(row);
            let cost = worker_cost(row, pricing(prices, model));
            self.record_model(model, &tokens, cost)?;
            self.subagents_by_model
                .entry(model.clone())
                .or_default()
                .add(&tokens, cost)?;
            self.subagent.add(&tokens, cost)?;
            self.total.add(&tokens, cost)?;
        }
        Ok(())
    }

    fn finish(self, days: Option<i64>) -> JsonMap {
        let mut stats = JsonMap::from_iter([
            ("total_sessions".into(), self.sessions.into()),
            ("total_messages".into(), self.messages.into()),
            (
                "total_input_tokens".into(),
                self.total.tokens.input_tokens.into(),
            ),
            (
                "total_cache_read_tokens".into(),
                self.total.tokens.cache_read_tokens.into(),
            ),
            (
                "total_output_tokens".into(),
                self.total.tokens.output_tokens.into(),
            ),
            ("total_cost".into(), self.total.cost.into()),
            (
                "subagent_input_tokens".into(),
                self.subagent.tokens.input_tokens.into(),
            ),
            (
                "subagent_output_tokens".into(),
                self.subagent.tokens.output_tokens.into(),
            ),
            (
                "subagent_cache_read_tokens".into(),
                self.subagent.tokens.cache_read_tokens.into(),
            ),
            ("subagent_cost".into(), self.subagent.cost.into()),
            ("subagents_by_model".into(), json!(self.subagents_by_model)),
            ("by_model".into(), json!(self.by_model)),
        ]);
        if let Some(days) = days {
            stats.insert("days".into(), days.into());
        }
        stats
    }
}

fn period_inactive(directory: &Path, cutoff: f64) -> Result<bool> {
    let _lock = lock_journal(directory).map_err(err)?;
    let path = directory.join("summary.json");
    if !path.exists() {
        return Ok(false);
    }
    let summary = read_json(&path)?;
    let updated = summary
        .get("updated_at")
        .map(float)
        .unwrap_or(cutoff)
        .max(float(&summary["latest_worker_usage"]));
    if updated >= cutoff {
        return Ok(false);
    }
    for entry in read_events(directory, false, false).map_err(err)? {
        let event = entry.map_err(err)?;
        if event["kind"] == "subagent_usage" && float(&event["timestamp"]) >= cutoff
            || event["kind"] == "message" && float(&event["metadata"]["updated_at"]) >= cutoff
        {
            return Ok(false);
        }
    }
    Ok(true)
}
fn period_statistics(days: i64, repo: &JsonSessionRepository) -> Result<JsonMap> {
    let mut stats = Statistics::default();
    let cutoff = now() - days as f64 * 86400.;
    let mut prices = Prices::new();
    for dir in list_dirs(&repo.root).unwrap_or_default() {
        if period_inactive(&dir, cutoff).unwrap_or(false) || !dir.join("history.json").exists() {
            continue;
        }
        let Ok((data, events, _)) = _read_archive(&dir, true) else {
            continue;
        };
        if !data.is_object() || data.get("messages").is_some_and(|v| !v.is_array()) {
            continue;
        }
        let Ok(data) = recover_history(&events, data) else {
            continue;
        };
        let mut period_messages = 0;
        let mut period_activity = false;
        let mut rows = Vec::new();
        let mut in_period = Vec::new();
        for msg in arr(&data["messages"]).iter().filter(|v| v.is_object()) {
            let role = match text(&msg["role"]) {
                "user" if msg["synthetic"] == true => "runtime_event",
                other => other,
            };
            let timestamp = float(&msg["timestamp"]);
            let usage = if role == "assistant" {
                msg["usage"].as_object().cloned()
            } else {
                None
            };
            rows.push((
                text(&msg["id"]).to_owned(),
                timestamp,
                role.to_owned(),
                number(&msg["tokens"]),
                text(&msg["model"]).to_owned(),
                usage,
            ));
            if role == "user" && timestamp >= cutoff {
                period_messages += 1;
                period_activity = true;
            } else if role == "assistant" {
                let current = timestamp >= cutoff;
                period_activity |= current;
                in_period.push(current);
            }
        }
        let compressions = arr(&data["compressions"])
            .iter()
            .map(|v| {
                let c = CompressionRecord::from_value(v)?;
                Ok((c.round_count, c.through_message_id, c.summary))
            })
            .collect::<Result<Vec<_>>>()
            .unwrap_or_default();
        let base = number(&data["compressed_stats"]["messages"]);
        let usages = (repo.usage_iterator)(&rows, &*repo.token_counter, &compressions, base)
            .or_else(|_| (repo.usage_iterator)(&rows, &*repo.token_counter, &[], base))?;
        let mut models = IndexSet::new();
        let mut last = String::new();
        for ((model, input, output, usage), current) in usages.into_iter().zip(in_period) {
            if !current {
                continue;
            }
            let params = cache_cost_params(usage.as_ref());
            let tokens = TokenUsage {
                input_tokens: input,
                output_tokens: output,
                cache_read_tokens: params.cache_read_tokens.clamp(0, input.max(0)),
            };
            if matches!(model.as_str(), "unknown" | "") {
                stats.total.add(&tokens, 0.0)?;
                continue;
            }
            let price = pricing(&mut prices, &model);
            let cost = input_cost_with_cache(input, price.0, params)
                + output as f64 * price.1 / 1_000_000.0;
            stats.record_model(&model, &tokens, cost)?;
            stats.total.add(&tokens, cost)?;
            models.insert(model.clone());
            last = model;
        }
        let usage = history_usage(&data, cutoff, &events)?;
        if !period_activity && usage.is_empty() {
            continue;
        }
        stats.record_workers(&usage, &mut prices)?;
        stats.record_session(&models, &last, period_messages)?;
    }
    Ok(stats.finish(Some(days)))
}

fn statistics_source(
    directory: &Path,
    repo: &JsonSessionRepository,
) -> Result<Option<(Value, Vec<Value>)>> {
    {
        let _lock = lock_journal(directory).map_err(err)?;
        let events = journal_events(directory, false, true)?;
        let summary = directory.join("summary.json");
        if summary.exists() {
            let mut value = read_json(&summary)?;
            if !value.is_object() {
                return Ok(None);
            }
            if !_summary_needs_history(&value, &events) {
                // Legacy summaries lack per-model counters. Read their history
                // under the same lock, never from another root or an older save.
                if !value["subagent_usage"].is_object() {
                    value["subagent_usage"] =
                        Value::Object(legacy_subagent_usage(directory, &value)?);
                }
                return Ok(Some((value, events)));
            }
        }
        if events.is_empty() {
            return Ok(None);
        }
    }
    let (archive, events, _) = _read_archive(directory, true)?;
    let session = _load_from_dir(directory, archive, &events, repo, true)?;
    if session.message_count() == 0 {
        return Ok(None);
    }
    let mut summary = session.summary()?;
    summary.insert("journal_position".into(), json!(session.journal_position()));
    Ok(Some((Value::Object(summary), events)))
}
/// Current summaries contain whole-session counts, including all compressed
/// and unattributed turns. Fill missing legacy fields from their components;
/// never add the archived prefix a second time to an already complete total.
fn foreground_totals(data: &Value, known: &TokenUsage) -> Result<TokenUsage> {
    let combined = known
        .checked_add(&counters(&data["compressed_stats"]))
        .ok_or("compressed token count exceeds supported range")?;
    let count = |field: &str, fallback| data.get(field).and_then(int_value).unwrap_or(fallback);
    Ok(TokenUsage {
        input_tokens: count("input_tokens", combined.input_tokens),
        output_tokens: count("output_tokens", combined.output_tokens),
        cache_read_tokens: count("cache_read_tokens", combined.cache_read_tokens),
    })
}

pub(super) fn collect(repo: &JsonSessionRepository, days: Option<i64>) -> Result<JsonMap> {
    if let Some(days) = days {
        return period_statistics(days, repo);
    }
    let mut stats = Statistics::default();
    let mut prices = Prices::new();
    for dir in list_dirs(&repo.root).unwrap_or_default() {
        let Ok(Some((mut data, events))) = statistics_source(&dir, repo) else {
            continue;
        };
        let mut models = IndexSet::new();
        let mut known = Charges::default();
        for (model, row) in data["cost_by_model"].as_object().into_iter().flatten() {
            if matches!(model.as_str(), "unknown" | "") || !row.is_object() {
                continue;
            }
            models.insert(model.clone());
            let tokens = counters(row);
            let cost = model_cost(model, row, &mut prices);
            known.add(&tokens, cost)?;
            stats.record_model(model, &tokens, cost)?;
        }
        let totals = foreground_totals(&data, &known.tokens)?;
        stats
            .total
            .add(&totals, known.cost + compressed_cost(&data))?;

        let mut usage = match data["subagent_usage"].take() {
            Value::Object(usage) => usage,
            _ => JsonMap::new(),
        };
        // Older summaries can omit the cache field. Normalize before replaying new deltas.
        for tokens in usage.values_mut() {
            if !tokens.is_object() {
                *tokens = json!({});
            }
            for key in ["input_tokens", "output_tokens", "cache_read_tokens"] {
                tokens[key] = json!(number(&tokens[key]));
            }
        }
        journal_usage(
            &events,
            number(&data["journal_position"]),
            0.0,
            &mut usage,
            None,
        )?;
        stats.record_workers(&usage, &mut prices)?;
        stats.record_session(
            &models,
            text(&data["last_model"]),
            number(&data["messages"]),
        )?;
    }
    Ok(stats.finish(None))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn old_partial_totals_are_filled_one_counter_at_a_time() {
        let current = counters(&json!({"input_tokens":8,"output_tokens":9,"cache_read_tokens":1}));
        let legacy = json!({
            "input_tokens":408,
            "compressed_stats":{"input_tokens":400,"output_tokens":200,"cache_read_tokens":50}
        });
        assert_eq!(
            foreground_totals(&legacy, &current).unwrap(),
            TokenUsage {
                input_tokens: 408,
                output_tokens: 209,
                cache_read_tokens: 51
            }
        );
    }

    #[test]
    fn unlabelled_last_model_does_not_drop_the_message_remainder() {
        let mut stats = Statistics::default();
        let models = IndexSet::from(["first".to_owned(), "second".to_owned()]);
        for model in &models {
            stats
                .record_model(model, &TokenUsage::default(), 0.0)
                .unwrap();
        }
        stats.record_session(&models, "unknown", 5).unwrap();
        let result = stats.finish(None);
        assert_eq!(result["by_model"]["first"]["messages"], 3);
        assert_eq!(result["by_model"]["second"]["messages"], 2);
    }
}
