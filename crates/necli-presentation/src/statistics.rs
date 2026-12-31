use crate::{
    application::sessions::{
        accounting::{derived_reply, read_price_quote},
        session::Session,
    },
    core::{
        models::{
            primitives::JsonMap,
            usage::{cache_cost_params, input_cost_with_cache, int_value, CacheCostParams},
        },
        ports::pricing::ModelStatisticsCatalog,
    },
};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};

pub const SECTIONS: [&str; 4] = ["session", "turns", "models", "history"];
pub const PERIODS: [Option<i64>; 4] = [Some(1), Some(7), Some(30), None];

pub fn clean(text: &str) -> String {
    text.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .replace(char::is_control, "�")
}

fn number(row: &JsonMap, key: &str) -> i64 {
    row.get(key).and_then(int_value).unwrap_or_default()
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Usage {
    pub input: i64,
    pub cache: i64,
    pub output: i64,
    pub cost: f64,
    pub unpriced: bool,
}

impl Usage {
    fn from_row(row: &Value, cost: &str) -> Self {
        Self {
            input: int_value(&row["input_tokens"]).unwrap_or_default(),
            cache: int_value(&row["cache_read_tokens"]).unwrap_or_default(),
            output: int_value(&row["output_tokens"]).unwrap_or_default(),
            cost: row[cost].as_f64().unwrap_or_default(),
            unpriced: row["cost_known"] == false || row["unpriced"] == true,
        }
    }

    pub fn tokens(&self) -> i64 {
        self.input.saturating_add(self.output)
    }

    pub fn estimate(&self) -> Option<f64> {
        (!self.unpriced).then_some(self.cost)
    }

    fn add(&mut self, other: &Self) {
        self.input += other.input;
        self.cache += other.cache;
        self.output += other.output;
        self.cost += other.cost;
        self.unpriced |= other.unpriced;
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Model {
    pub name: String,
    pub main: Usage,
    pub workers: Usage,
}

impl Model {
    pub fn total(&self) -> Usage {
        let mut total = self.main.clone();
        total.add(&self.workers);
        total
    }
}

fn sorted_models(mut models: Vec<Model>) -> Vec<Model> {
    models.sort_by(|a, b| {
        let (left, right) = (a.total(), b.total());
        right
            .estimate()
            .partial_cmp(&left.estimate())
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| right.tokens().cmp(&left.tokens()))
            .then_with(|| a.name.cmp(&b.name))
    });
    models
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Turn {
    pub num: usize,
    pub ts: f64,
    pub prompt: String,
    pub model: String,
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub reasoning: i64,
    pub cache_read: i64,
    pub cost: f64,
    pub unpriced: bool,
    pub wall: f64,
    pub replies: i64,
    pub calls: i64,
    pub workers: Usage,
    pub worker_requests: i64,
    pub worker_calls: i64,
}

impl Turn {
    pub fn main(&self) -> Usage {
        Usage {
            input: self.input_tokens,
            output: self.output_tokens,
            cache: self.cache_read,
            cost: self.cost,
            unpriced: self.unpriced,
        }
    }

    pub fn total(&self) -> Usage {
        let mut total = self.main();
        total.add(&self.workers);
        total
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Snapshot {
    pub title: String,
    pub model: String,
    pub context_used: i64,
    pub context_limit: i64,
    pub billed_input: i64,
    pub output: i64,
    pub reasoning: i64,
    pub cache_read: i64,
    pub total_cost: f64,
    pub main_unpriced: bool,
    pub subagent_cost: f64,
    pub subagent_unpriced: bool,
    pub subagent_input: i64,
    pub subagent_output: i64,
    pub subagent_cache_read: i64,
    pub elapsed: f64,
    pub compression_count: usize,
    pub requests: i64,
    pub calls: i64,
    pub archived_turns: usize,
    pub turns: Vec<Turn>,
    pub models: Vec<Model>,
}

impl Snapshot {
    pub fn turn_count(&self) -> usize {
        self.turns.len() + self.archived_turns
    }

    pub fn estimate(&self) -> Option<f64> {
        (!self.main_unpriced && !self.subagent_unpriced).then_some(self.total_cost)
    }

    pub fn tokens(&self) -> i64 {
        self.billed_input + self.output + self.subagent_input + self.subagent_output
    }
}

fn worker_usage(row: &Value, rates: Option<(f64, f64)>) -> Usage {
    let mut usage = Usage::from_row(row, "cost");
    if let Some((input, output)) = rates {
        let params = CacheCostParams {
            cache_read_tokens: usage.cache,
            ..Default::default()
        };
        usage.cost = input_cost_with_cache(usage.input, input, params)
            + usage.output as f64 * output / 1_000_000.;
    } else {
        usage.unpriced = usage.tokens() > 0;
    }
    usage
}

pub fn msg_cost(
    model: &str,
    input: i64,
    output: i64,
    usage: Option<&JsonMap>,
    catalog: &dyn ModelStatisticsCatalog,
    prices: &mut HashMap<String, Option<(f64, f64)>>,
) -> Option<f64> {
    if input == 0 && output == 0 {
        return Some(0.);
    }
    let (price_in, price_out) = read_price_quote(usage).unwrap_or_else(|| {
        *prices
            .entry(model.into())
            .or_insert_with(|| catalog.known_pricing(model))
    })?;
    let params = cache_cost_params(usage);
    Some(input_cost_with_cache(input, price_in, params) + output as f64 * price_out / 1_000_000.)
}

pub fn collect(
    session: &Session,
    active_model: &str,
    catalog: &dyn ModelStatisticsCatalog,
) -> Result<Snapshot, String> {
    let mut turns = Vec::<Turn>::new();
    let mut requests = 0;
    let mut calls = 0;
    let mut usages = session.assistant_usage()?.into_iter();
    let mut prices = HashMap::new();
    let archived_turns = session
        ._compressed_stats
        .as_ref()
        .map_or(0, |row| number(row, "messages").max(0) as usize);
    for msg in &session.messages {
        match msg.role.as_str() {
            "user" if !msg.synthetic => turns.push(Turn {
                num: archived_turns + turns.len() + 1,
                ts: msg.timestamp,
                prompt: clean(&msg.content()?),
                ..Default::default()
            }),
            "tool_call" => {
                let count = msg.tool_call_count()? as i64;
                calls += count;
                if let Some(turn) = turns.last_mut() {
                    turn.calls += count;
                }
            }
            "assistant" => {
                let (model, input, output, usage) =
                    usages.next().ok_or("Missing assistant usage")?;
                if derived_reply(msg.usage.as_ref()) {
                    continue;
                }
                requests += 1;
                let Some(turn) = turns.last_mut() else {
                    continue;
                };
                turn.wall = (msg.timestamp - turn.ts).max(0.);
                match msg_cost(&model, input, output, usage.as_ref(), catalog, &mut prices) {
                    Some(cost) => turn.cost += cost,
                    None => turn.unpriced = true,
                }
                turn.replies += 1;
                turn.input_tokens += input;
                turn.output_tokens += output;
                if let Some(row) = &usage {
                    turn.reasoning += number(row, "reasoning");
                    turn.cache_read += number(row, "cache_read").clamp(0, input.max(0));
                }
                if !model.is_empty() {
                    turn.model = model;
                }
            }
            _ => {}
        }
    }
    let mut models = BTreeMap::<String, Model>::new();
    for (name, row) in session._compute_cost()? {
        let main = Usage::from_row(&row, "total_cost");
        if main.tokens() > 0 {
            models.insert(
                name.clone(),
                Model {
                    name: clean(&name),
                    main,
                    ..Default::default()
                },
            );
        }
    }
    let mut workers = Usage::default();
    let mut worker_prices = HashMap::new();
    let mut worker = |model: &str, row: &Value| {
        let rates = worker_prices
            .entry(model.to_owned())
            .or_insert_with(|| session.accounting.pricing.known_pricing(model));
        worker_usage(row, *rates)
    };
    for (name, row) in &session.subagent_usage {
        let usage = worker(name, row);
        workers.add(&usage);
        let model = models.entry(name.clone()).or_insert_with(|| Model {
            name: clean(name),
            ..Default::default()
        });
        model.workers = usage;
    }
    let starts = session
        .subagent_runs
        .iter()
        .filter_map(|run| {
            Some((
                run.get("run_id")?.as_str()?,
                run.get("created_at")?.as_f64()?,
            ))
        })
        .collect::<HashMap<_, _>>();
    for activity in &session.subagent_activity {
        let data = activity.materialize()?;
        let Some(samples) = data.get("usage_samples").and_then(Value::as_array) else {
            continue;
        };
        let start = data
            .get("run_id")
            .and_then(Value::as_str)
            .and_then(|id| starts.get(id).copied())
            .or_else(|| samples.first()?[0].as_f64());
        let Some(start) = start else { continue };
        let index = turns.partition_point(|turn| turn.ts <= start);
        let Some(turn) = turns[..index].last_mut() else {
            continue;
        };
        turn.worker_calls += data
            .get("calls")
            .and_then(Value::as_array)
            .map_or(0, Vec::len) as i64;
        for sample in samples {
            let name = sample[1].as_str().unwrap_or_default();
            turn.workers.add(&worker(name, &sample[2]));
            turn.worker_requests += 1;
        }
    }
    let model = if active_model.is_empty() {
        session.last_model()
    } else {
        active_model
    };
    Ok(Snapshot {
        title: clean(if session.title.is_empty() {
            &session.id
        } else {
            &session.title
        }),
        model: clean(model),
        context_used: session.context_tokens()?,
        context_limit: catalog.get_context_limit(model),
        total_cost: session.total_cost()?,
        main_unpriced: session.agent_cost_estimate()?.is_none(),
        subagent_cost: workers.cost,
        subagent_unpriced: workers.unpriced
            || workers.input != session.subagent_input_tokens
            || workers.output != session.subagent_output_tokens,
        billed_input: session.input_tokens()?,
        output: session.output_tokens(),
        subagent_input: session.subagent_input_tokens,
        subagent_output: session.subagent_output_tokens,
        subagent_cache_read: session.subagent_cache_read_tokens,
        reasoning: turns.iter().map(|turn| turn.reasoning).sum(),
        cache_read: session.cache_read_tokens(),
        elapsed: (session.updated_at - session.created_at).max(0.),
        compression_count: session.compressions.len(),
        requests,
        calls,
        archived_turns,
        turns,
        models: sorted_models(models.into_values().collect()),
    })
}

#[derive(Clone, Copy, Debug, Default)]
pub struct Point {
    pub tokens: i64,
    pub turns: i64,
    pub cost: Option<f64>,
}

impl Point {
    fn from_row(row: &Value) -> Self {
        let usage = Usage::from_row(row, "cost");
        Self {
            tokens: usage.tokens(),
            turns: row["turns"].as_i64().unwrap_or_default(),
            cost: usage.estimate(),
        }
    }
}

#[derive(Debug)]
pub struct History {
    pub sessions: i64,
    pub total: Point,
    pub previous: Option<Point>,
    pub series: Vec<Point>,
    pub models: Vec<Model>,
}

impl From<&JsonMap> for History {
    fn from(data: &JsonMap) -> Self {
        let mut models = Vec::new();
        let workers = data.get("subagents_by_model");
        for (name, row) in data
            .get("by_model")
            .and_then(Value::as_object)
            .into_iter()
            .flatten()
        {
            let workers = workers
                .and_then(|rows| rows.get(name))
                .map(|row| Usage::from_row(row, "cost"))
                .unwrap_or_default();
            let mut main = Usage::from_row(row, "cost");
            main.input -= workers.input;
            main.cache -= workers.cache;
            main.output -= workers.output;
            main.cost = (main.cost - workers.cost).max(0.);
            models.push(Model {
                name: clean(name),
                main,
                workers,
            });
        }
        let cost = data
            .get("total_cost")
            .and_then(Value::as_f64)
            .filter(|_| data.get("unpriced") != Some(&Value::Bool(true)));
        Self {
            sessions: number(data, "total_sessions"),
            total: Point {
                tokens: number(data, "total_input_tokens")
                    .saturating_add(number(data, "total_output_tokens")),
                turns: number(data, "total_messages"),
                cost,
            },
            previous: data.get("previous").map(Point::from_row),
            series: data
                .get("series")
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .map(Point::from_row)
                .collect(),
            models: sorted_models(models),
        }
    }
}
