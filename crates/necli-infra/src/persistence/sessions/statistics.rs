//! Fold current summaries and legacy histories into the same statistics view.
use super::{
    _load_from_dir, _summary_needs_history, arr, db, err, float, journal_events,
    loads_bytes_strict, loads_file_text, now, number, read_history, recover_history, text, truthy,
    unapplied_progress, CompressionRecord, JsonMap, JsonSessionRepository, Result,
};
use crate::{
    application::sessions::accounting::read_price_quote,
    core::models::{
        agent::TokenUsage,
        usage::{cache_cost_params, input_cost_with_cache, int_value, CacheCostParams},
    },
    infrastructure::model_catalog as app_models,
};
use indexmap::{IndexMap, IndexSet};
use rusqlite::{params, Connection};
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
    usage: &mut JsonMap,
) -> Result<TokenUsage> {
    let mut total = TokenUsage::default();
    for event in unapplied_progress(events, position) {
        if event["kind"] != "subagent_usage" {
            continue;
        }
        if float(&event["timestamp"]) < 0.0 {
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
fn worker_samples(
    data: &Value,
    events: &[Value],
    mut record: impl FnMut(f64, &str, TokenUsage) -> Result<()>,
) -> Result<()> {
    let mut recorded = HashSet::new();
    for worker in arr(&data["subagent_activity"]) {
        let Some(samples) = worker.get("usage_samples") else {
            continue;
        };
        recorded.insert(text(&worker["run_id"]).to_string());
        for sample in arr(samples) {
            let model = text(&sample[1]);
            if !model.is_empty() {
                record(float(&sample[0]), model, counters(&sample[2]))?;
            }
        }
    }
    for event in unapplied_progress(events, number(&data["journal_position"])) {
        if event["kind"] == "subagent_usage" {
            recorded.insert(text(&event["run_id"]).to_owned());
            let model = text(&event["model"]);
            if !model.is_empty() {
                record(float(&event["timestamp"]), model, counters(&event["usage"]))?;
            }
        }
    }
    for run in arr(&data["subagent_runs"]) {
        if !run.is_object() || recorded.contains(text(&run["run_id"])) {
            continue;
        }
        for buffer in arr(&run["buffers"]) {
            let model = text(&buffer["model_label"]);
            if !model.is_empty() {
                record(float(&run["created_at"]), model, counters(buffer))?;
            }
        }
    }
    Ok(())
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
    match read_history(directory) {
        Ok(history) if history.is_object() => {
            let mut usage = JsonMap::new();
            worker_samples(&history, &[], |_, model, tokens| {
                tokens.accumulate_for(&mut usage, model)
            })?;
            Ok(usage)
        }
        _ => {
            log::debug!("statistics: subagent usage parse {} failed", path.display());
            Ok(JsonMap::new())
        }
    }
}
fn worker_cost(tokens: &TokenUsage, prices: (f64, f64)) -> f64 {
    input_cost_with_cache(
        tokens.input_tokens,
        prices.0,
        CacheCostParams {
            cache_read_tokens: tokens.cache_read_tokens,
            ..Default::default()
        },
    ) + tokens.output_tokens as f64 * prices.1 / 1_000_000.0
}
pub(super) fn worker_usage_cost(usage: &JsonMap, prices: &mut Prices) -> f64 {
    usage
        .iter()
        .map(|(model, tokens)| worker_cost(&counters(tokens), pricing(prices, model)))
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
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    unpriced: bool,
}

#[derive(Default, Serialize)]
struct Interval {
    turns: i64,
    #[serde(flatten)]
    charges: Charges,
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
            let cost = worker_cost(&tokens, pricing(prices, model));
            self.record_model(model, &tokens, cost)?;
            let worker = self.subagents_by_model.entry(model.clone()).or_default();
            worker.add(&tokens, cost)?;
            if (tokens.input_tokens > 0 || tokens.output_tokens > 0)
                && app_models::_find_model_definition(model).is_none()
            {
                worker.unpriced = true;
                self.total.unpriced = true;
            }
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
        if self.total.unpriced {
            stats.insert("unpriced".into(), true.into());
        }
        if let Some(days) = days {
            stats.insert("days".into(), days.into());
        }
        stats
    }
}

pub(super) struct Sample {
    timestamp: f64,
    kind: &'static str,
    model: String,
    tokens: TokenUsage,
    billed: f64,
    quote: Option<Option<f64>>,
}

pub(super) fn usage_rows(
    repo: &JsonSessionRepository,
    data: &Value,
    events: &[Value],
) -> Result<Vec<Sample>> {
    let mut samples = Vec::new();
    let mut rows = Vec::new();
    let mut timestamps = Vec::new();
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
        if role == "user" {
            samples.push(Sample {
                timestamp,
                kind: "user",
                model: String::new(),
                tokens: TokenUsage::default(),
                billed: 0.0,
                quote: None,
            });
        } else if role == "assistant" {
            timestamps.push(timestamp);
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
    for ((model, input, output, usage), timestamp) in usages.into_iter().zip(timestamps) {
        let params = cache_cost_params(usage.as_ref());
        let tokens = TokenUsage {
            input_tokens: input,
            output_tokens: output,
            cache_read_tokens: params.cache_read_tokens.clamp(0, input.max(0)),
        };
        samples.push(Sample {
            timestamp,
            kind: "assistant",
            model,
            tokens,
            billed: input_cost_with_cache(input, 1_000_000.0, params),
            quote: read_price_quote(usage.as_ref()).map(|rates| {
                rates.map(|(price_in, price_out)| {
                    input_cost_with_cache(input, price_in, params)
                        + output as f64 * price_out / 1_000_000.
                })
            }),
        });
    }
    worker_samples(data, events, |timestamp, model, tokens| {
        samples.push(Sample {
            timestamp,
            kind: "worker",
            model: model.to_owned(),
            tokens,
            billed: 0.0,
            quote: None,
        });
        Ok(())
    })?;
    Ok(samples)
}

pub(super) fn publish(conn: &Connection, id: &str, samples: &[Sample]) -> rusqlite::Result<()> {
    conn.execute("DELETE FROM session_usage WHERE session=?", [id])?;
    let mut insert =
        conn.prepare_cached("INSERT INTO session_usage VALUES(?,?,?,?,?,?,?,?,?,?,?)")?;
    for (ordinal, sample) in samples.iter().enumerate() {
        let tokens = &sample.tokens;
        insert.execute(params![
            id,
            ordinal,
            sample.timestamp,
            sample.kind,
            sample.model,
            tokens.input_tokens,
            tokens.output_tokens,
            tokens.cache_read_tokens,
            sample.billed,
            sample.quote.is_some(),
            sample.quote.flatten()
        ])?;
    }
    conn.execute(
        "UPDATE sessions SET stats_revision=revision WHERE id=?",
        [id],
    )?;
    Ok(())
}

fn recover_samples(
    tx: &Connection,
    repo: &JsonSessionRepository,
    id: &str,
) -> Result<Option<Vec<Sample>>> {
    let events = journal_events(tx, id, false, true).map_err(err)?;
    let Ok(bytes) = db::history(tx, id) else {
        return Ok(None);
    };
    let Ok(data) = loads_bytes_strict(&bytes) else {
        return Ok(None);
    };
    let Ok(data) = recover_history(&events, data) else {
        return Ok(None);
    };
    usage_rows(repo, &data, &events).map(Some)
}

fn period_statistics(days: i64, repo: &JsonSessionRepository) -> Result<JsonMap> {
    if days <= 0 {
        return Err("Statistics period must be positive".into());
    }
    let duration = days as f64 * 86_400.;
    let cutoff = now() - duration;
    let count = if days == 1 { 24 } else { days.min(90) as usize };
    let mut series: Vec<Interval> = (0..count).map(|_| Interval::default()).collect();
    let mut previous = Interval::default();
    let mut conn = db::open(&repo.root)?;
    let mut tx = conn.transaction().map_err(err)?;
    let mut missing = Vec::new();
    {
        let mut stmt = tx
            .prepare("SELECT id,revision FROM sessions WHERE stats_revision!=revision")
            .map_err(err)?;
        let mut rows = stmt.query([]).map_err(err)?;
        while let Some(row) = rows.next().map_err(err)? {
            let id: String = row.get(0).map_err(err)?;
            let revision: i64 = row.get(1).map_err(err)?;
            if let Some(samples) = recover_samples(&tx, repo, &id)? {
                missing.push((id, revision, samples));
            }
        }
    }
    if !missing.is_empty() {
        tx.commit().map_err(err)?;
        tx = conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(err)?;
        let mut prepared: HashMap<_, _> = missing
            .into_iter()
            .map(|(id, rev, rows)| ((id, rev), rows))
            .collect();
        let dirty = tx
            .prepare("SELECT id,revision FROM sessions WHERE stats_revision!=revision")
            .map_err(err)?
            .query_map([], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, i64>(1)?))
            })
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        for key in dirty {
            let samples = if let Some(samples) = prepared.remove(&key) {
                samples
            } else if let Some(samples) = recover_samples(&tx, repo, &key.0)? {
                samples
            } else {
                continue;
            };
            publish(&tx, &key.0, &samples).map_err(err)?;
        }
    }
    let mut stmt = tx.prepare(
        "SELECT u.session,kind,model,count(*),sum(input),sum(output),sum(cache_read),sum(billed),
                max(ordinal),has_quote,sum(quoted_cost),
                CASE WHEN timestamp<?1 THEN -1 ELSE min(?2,cast((timestamp-?1)/?3 AS INTEGER)) END AS bucket
         FROM session_usage u JOIN sessions s ON s.id=u.session AND s.stats_revision=s.revision
         WHERE timestamp>=?4 GROUP BY u.session,kind,model,has_quote,quoted_cost IS NULL,bucket
         ORDER BY s.updated DESC,u.session,min(ordinal)"
    ).map_err(err)?;
    let mut rows = stmt
        .query(params![
            cutoff,
            count - 1,
            duration / count as f64,
            cutoff - duration
        ])
        .map_err(err)?;
    let mut stats = Statistics::default();
    let mut prices = Prices::new();
    let mut session = String::new();
    let mut models = IndexSet::new();
    let mut last = String::new();
    let mut latest = -1;
    let mut messages = 0;
    let mut workers = JsonMap::new();
    while let Some(row) = rows.next().map_err(err)? {
        let bucket: i64 = row.get(11).map_err(err)?;
        let interval = if bucket < 0 {
            &mut previous
        } else {
            &mut series[bucket as usize]
        };
        let kind: String = row.get(1).map_err(err)?;
        let model: String = row.get(2).map_err(err)?;
        let tokens = TokenUsage {
            input_tokens: row.get(4).map_err(err)?,
            output_tokens: row.get(5).map_err(err)?,
            cache_read_tokens: row.get(6).map_err(err)?,
        };
        let quoted: bool = row.get(9).map_err(err)?;
        let estimate = if kind == "user" {
            increase(&mut interval.turns, row.get(3).map_err(err)?)?;
            Some(0.)
        } else if quoted {
            row.get::<_, Option<f64>>(10).map_err(err)?
        } else if app_models::_find_model_definition(&model).is_none() {
            None
        } else {
            let price = pricing(&mut prices, &model);
            if kind == "worker" {
                Some(worker_cost(&tokens, price))
            } else {
                let billed: f64 = row.get(7).map_err(err)?;
                Some((billed * price.0 + tokens.output_tokens as f64 * price.1) / 1_000_000.)
            }
        };
        let unpriced = estimate.is_none() && (tokens.input_tokens > 0 || tokens.output_tokens > 0);
        let cost = estimate.unwrap_or_default();
        interval.charges.add(&tokens, cost)?;
        interval.charges.unpriced |= unpriced;
        if bucket < 0 {
            continue;
        }
        stats.total.unpriced |= unpriced;
        let id: String = row.get(0).map_err(err)?;
        if id != session {
            if !session.is_empty() {
                stats.record_workers(&workers, &mut prices)?;
                stats.record_session(&models, &last, messages)?;
            }
            session = id;
            models.clear();
            workers.clear();
            last.clear();
            latest = -1;
            messages = 0;
        }
        if kind == "user" {
            increase(&mut messages, row.get(3).map_err(err)?)?;
        } else if kind == "worker" {
            tokens.accumulate_for(&mut workers, &model)?;
        } else if matches!(model.as_str(), "unknown" | "") {
            stats.total.add(&tokens, cost)?;
        } else {
            let ordinal: i64 = row.get(8).map_err(err)?;
            stats.record_model(&model, &tokens, cost)?;
            stats.by_model[&model].charges.unpriced |= unpriced;
            stats.total.add(&tokens, cost)?;
            if ordinal > latest {
                latest = ordinal;
                last.clone_from(&model);
            }
            models.insert(model);
        }
    }
    if !session.is_empty() {
        stats.record_workers(&workers, &mut prices)?;
        stats.record_session(&models, &last, messages)?;
    }
    drop(rows);
    drop(stmt);
    tx.commit().map_err(err)?;
    let mut result = stats.finish(Some(days));
    result.insert("series".into(), json!(series));
    result.insert("previous".into(), json!(previous));
    Ok(result)
}

fn statistics_source(
    tx: &Connection,
    repo: &JsonSessionRepository,
    id: &str,
    raw: Option<&str>,
    pending: bool,
) -> Result<Option<(Value, Vec<Value>)>> {
    let events = if pending {
        journal_events(tx, id, false, true).map_err(err)?
    } else {
        Vec::new()
    };
    if let Some(mut value) = raw.map(loads_file_text).transpose()? {
        if !value.is_object() {
            return Ok(None);
        }
        if !_summary_needs_history(&value, &events) {
            if !value["subagent_usage"].is_object() {
                value["subagent_usage"] =
                    Value::Object(legacy_subagent_usage(&repo.root.join(id), &value)?);
            }
            return Ok(Some((value, events)));
        }
    }
    if events.is_empty() {
        return Ok(None);
    }
    let archive = loads_bytes_strict(&db::history(tx, id).map_err(err)?).map_err(err)?;
    let session = _load_from_dir(&repo.root.join(id), archive, &events, repo, true)?;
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
    let mut conn = db::open(&repo.root)?;
    let tx = conn.transaction().map_err(err)?;
    let mut recovered = Vec::new();
    let mut stmt = tx.prepare(
        "SELECT s.id,coalesce(r.summary,s.summary),r.session IS NULL AND EXISTS(
             SELECT 1 FROM events WHERE session=s.id AND kind!='checkpoint'
         ),s.revision FROM sessions s LEFT JOIN recovered_usage r ON r.session=s.id ORDER BY s.updated DESC"
    ).map_err(err)?;
    let mut rows = stmt.query([]).map_err(err)?;
    while let Some(row) = rows.next().map_err(err)? {
        let id: String = row.get(0).map_err(err)?;
        let raw: Option<String> = row.get(1).map_err(err)?;
        let pending = row.get(2).map_err(err)?;
        let Ok(Some((mut data, events))) =
            statistics_source(&tx, repo, &id, raw.as_deref(), pending)
        else {
            continue;
        };
        stats.total.unpriced |= data["cost_known"] == false;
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
            if row["cost_known"] == false {
                stats.total.unpriced = true;
                stats.by_model[model].charges.unpriced = true;
            }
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
        journal_usage(&events, number(&data["journal_position"]), &mut usage)?;
        stats.record_workers(&usage, &mut prices)?;
        if pending {
            data["subagent_usage"] = Value::Object(usage);
            let revision: i64 = row.get(3).map_err(err)?;
            recovered.push((id, revision, serde_json::to_string(&data).map_err(err)?));
        }
        stats.record_session(
            &models,
            text(&data["last_model"]),
            number(&data["messages"]),
        )?;
    }
    drop(rows);
    drop(stmt);
    tx.commit().map_err(err)?;
    if !recovered.is_empty() {
        let tx = conn
            .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
            .map_err(err)?;
        for (id, revision, summary) in recovered {
            tx.execute(
                "INSERT OR IGNORE INTO recovered_usage SELECT id,? FROM sessions WHERE id=? AND revision=?",
                params![summary, id, revision],
            ).map_err(err)?;
        }
        tx.commit().map_err(err)?;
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
