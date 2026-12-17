//! Apply a journal event as one change. A rejected record must not create
//! workers, publish half a token sample or finish only part of a tool call.
use super::{int_value, JsonMap, PayloadMapping, Session};
use crate::core::models::agent::TokenUsage;
use serde_json::{json, Value};

/// Existing resident call and sample arrays can be large. Edit them in place
/// after validation; only publish new or materialized workers on success.
fn update_worker(
    workers: &mut Vec<PayloadMapping>,
    run_id: &str,
    index: i64,
    edit: impl FnOnce(&mut JsonMap) -> Result<(), String>,
) -> Result<usize, String> {
    let pos = workers
        .iter()
        .position(|worker| {
            let data = worker.metadata();
            data.get("run_id").and_then(Value::as_str) == Some(run_id)
                && data.get("index").and_then(int_value) == Some(index)
        })
        .unwrap_or(workers.len());
    let mut staged = match workers.get_mut(pos) {
        Some(PayloadMapping::Resident(data)) => {
            edit(data)?;
            return Ok(pos);
        }
        Some(PayloadMapping::Archived(data)) => data.materialize()?,
        None => {
            let mut data = JsonMap::new();
            data.insert("run_id".into(), run_id.into());
            data.insert("index".into(), index.into());
            data.insert("model".into(), "".into());
            TokenUsage::default().write_counters(&mut data);
            data.insert("calls".into(), json!([]));
            data
        }
    };
    edit(&mut staged)?;
    if pos == workers.len() {
        workers.push(staged.into());
    } else {
        workers[pos] = staged.into();
    }
    Ok(pos)
}

/// Required fields are checked before switching an archived worker into memory.
/// Payloads stay borrowed until we actually append to the journal view.
enum Progress<'a> {
    Usage {
        delta: TokenUsage,
        sample: &'a JsonMap,
        iteration: &'a Value,
        timestamp: &'a Value,
    },
    Started(&'a Value),
    Finished {
        index: i64,
        fields: [(&'static str, &'a Value); 3],
    },
}

fn field<'a>(event: &'a JsonMap, key: &str) -> Result<&'a Value, String> {
    event
        .get(key)
        .ok_or_else(|| format!("missing event field: {key}"))
}

impl<'a> TryFrom<&'a JsonMap> for Progress<'a> {
    type Error = String;

    fn try_from(event: &'a JsonMap) -> Result<Self, String> {
        match field(event, "kind")?.as_str() {
            Some("subagent_usage") => {
                let sample = field(event, "usage")?.as_object().ok_or("invalid usage")?;
                // Unknown extensions remain in the original sample, but
                // identity and call history are never valid usage fields.
                const RESERVED: &[&str] = &[
                    "run_id",
                    "index",
                    "model",
                    "calls",
                    "completed_calls",
                    "usage_sequence",
                    "usage_samples",
                    "finished",
                ];
                if RESERVED.iter().any(|&key| sample.contains_key(key)) {
                    return Err("invalid subagent usage field".into());
                }
                Ok(Self::Usage {
                    delta: TokenUsage::try_from(sample)?,
                    sample,
                    iteration: field(event, "iteration")?,
                    timestamp: field(event, "timestamp")?,
                })
            }
            Some("subagent_tool_started") => {
                let call = field(event, "call")?;
                if !call.is_object() {
                    return Err("invalid subagent call".into());
                }
                Ok(Self::Started(call))
            }
            Some("subagent_tool_finished") => Ok(Self::Finished {
                index: int_value(field(event, "call_index")?).ok_or("invalid call_index")?,
                fields: [
                    ("finished_at", field(event, "finished_at")?),
                    ("completion_order", field(event, "completion_order")?),
                    ("result", field(event, "result")?),
                ],
            }),
            _ => Err("invalid subagent progress kind".into()),
        }
    }
}

fn calls(worker: &mut JsonMap) -> Result<&mut Vec<Value>, String> {
    worker
        .get_mut("calls")
        .and_then(Value::as_array_mut)
        .ok_or_else(|| "invalid calls".into())
}

impl Session {
    pub fn _subagent_worker(&mut self, run_id: &str, index: i64) -> Result<&mut JsonMap, String> {
        let pos = update_worker(&mut self.subagent_activity, run_id, index, |_| Ok(()))?;
        match &mut self.subagent_activity[pos] {
            PayloadMapping::Resident(worker) => Ok(worker),
            PayloadMapping::Archived(_) => unreachable!("updated workers are resident"),
        }
    }

    pub fn apply_subagent_progress(&mut self, event: &JsonMap) -> Result<(), String> {
        let run_id = field(event, "run_id")?.as_str().ok_or("invalid run_id")?;
        let index = int_value(field(event, "index")?).ok_or("invalid index")?;
        let model = field(event, "model")?.as_str().ok_or("invalid model")?;
        let progress = Progress::try_from(event)?;
        let totals = match &progress {
            Progress::Usage { delta, .. } => Some(self.next_subagent_totals(delta)?),
            _ => None,
        };
        let models = &mut self.subagent_usage;
        update_worker(&mut self.subagent_activity, run_id, index, |worker| {
            match progress {
                Progress::Usage {
                    delta,
                    sample,
                    iteration,
                    timestamp,
                } => {
                    let next = TokenUsage::try_from(&*worker)?
                        .checked_add(&delta)
                        .ok_or("worker token count exceeds supported range")?;
                    if worker
                        .get("usage_samples")
                        .is_some_and(|samples| !samples.is_array())
                    {
                        return Err("invalid samples".into());
                    }
                    if !model.is_empty() {
                        delta.accumulate_for(models, model)?;
                    }
                    next.write_counters(worker);
                    worker.insert("usage_sequence".into(), iteration.clone());
                    let samples = worker.entry("usage_samples").or_insert_with(|| json!([]));
                    if let Value::Array(samples) = samples {
                        samples.push(json!([timestamp, model, sample]));
                    }
                }
                Progress::Started(call) => calls(worker)?.push(call.clone()),
                Progress::Finished { mut index, fields } => {
                    let completed = worker
                        .get("completed_calls")
                        .map(|v| int_value(v).ok_or("invalid completed_calls"))
                        .transpose()?
                        .unwrap_or(0)
                        .checked_add(1)
                        .ok_or("completed call count exceeds supported range")?;
                    let calls = calls(worker)?;
                    if index < 0 {
                        index += calls.len() as i64;
                    }
                    let call = usize::try_from(index)
                        .ok()
                        .and_then(|i| calls.get_mut(i))
                        .and_then(Value::as_object_mut)
                        .ok_or("list index out of range")?;
                    for (key, value) in fields {
                        call.insert(key.into(), value.clone());
                    }
                    worker.insert("completed_calls".into(), completed.into());
                }
            }
            if !model.is_empty() {
                worker.insert("model".into(), model.into());
            }
            Ok(())
        })?;
        if let Some(totals) = totals {
            self.set_subagent_totals(totals);
        }
        Ok(())
    }

    fn next_subagent_totals(&self, delta: &TokenUsage) -> Result<TokenUsage, String> {
        TokenUsage {
            input_tokens: self.subagent_input_tokens,
            output_tokens: self.subagent_output_tokens,
            cache_read_tokens: self.subagent_cache_read_tokens,
        }
        .checked_add(delta)
        .ok_or_else(|| "subagent token count exceeds supported range".into())
    }

    fn set_subagent_totals(&mut self, totals: TokenUsage) {
        self.subagent_input_tokens = totals.input_tokens;
        self.subagent_output_tokens = totals.output_tokens;
        self.subagent_cache_read_tokens = totals.cache_read_tokens;
    }

    pub(crate) fn try_add_subagent_usage(
        &mut self,
        delta: TokenUsage,
        model: &str,
    ) -> Result<(), String> {
        let next = self.next_subagent_totals(&delta)?;
        if !model.is_empty() {
            delta.accumulate_for(&mut self.subagent_usage, model)?;
        }
        self.set_subagent_totals(next);
        Ok(())
    }

    pub fn add_subagent_usage(
        &mut self,
        input_tokens: i64,
        output_tokens: i64,
        cache_read_tokens: i64,
        model: &str,
    ) {
        let delta = TokenUsage {
            input_tokens,
            output_tokens,
            cache_read_tokens,
        };
        if let Err(error) = self.try_add_subagent_usage(delta, model) {
            log::warn!("Cannot accumulate subagent usage: {error}");
        }
    }
}
