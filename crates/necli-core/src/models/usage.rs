use super::{
    agent::TokenUsage,
    primitives::{JsonMap, JsonValue as Value},
};
use crate::json_parser::{coerce_json_float, parse_decimal_integer};
use serde::{Deserialize, Serialize};

/// Interpret an integer field from an existing provider or session payload.
pub fn int_value(v: &Value) -> Option<i64> {
    match v {
        Value::Bool(b) => Some(i64::from(*b)),
        Value::Number(n) if n.is_f64() => {
            // A Rust float-to-integer cast silently saturates. Keep the
            // upper bound exclusive: i64::MAX rounds up to 2^63 as f64.
            let value = n.as_f64()?;
            let lower = i64::MIN as f64;
            (lower..-lower).contains(&value).then_some(value as i64)
        }
        Value::Number(n) => n.as_i64(),
        Value::String(s) => parse_decimal_integer(s)?.as_i64(),
        _ => None,
    }
}

fn first_value(usage: Option<&JsonMap>, keys: &[&str]) -> i64 {
    keys.iter()
        .filter_map(|k| int_value(usage?.get(*k)?))
        .find(|&v| v != 0)
        .unwrap_or_default()
}

pub fn usage_parts(usage: Option<&JsonMap>) -> (i64, i64) {
    let mut input = first_value(usage, &["input_tokens", "input", "prompt_tokens"]);
    let mut output = first_value(usage, &["output_tokens", "output", "completion_tokens"]);
    let total = first_value(usage, &["total_tokens", "total"]);
    if total != 0 {
        if input == 0 && output != 0 {
            input = total.saturating_sub(output).max(0);
        } else if output == 0 && input != 0 {
            output = total.saturating_sub(input).max(0);
        } else if input == 0 && output == 0 {
            input = total;
        }
    }
    (input, output)
}

pub fn cache_read_part(usage: Option<&JsonMap>) -> i64 {
    first_value(
        usage,
        &[
            "cache_read",
            "cache_read_input_tokens",
            "cache_read_tokens",
            "cached_tokens",
        ],
    )
}

impl TryFrom<&JsonMap> for TokenUsage {
    type Error = String;

    fn try_from(data: &JsonMap) -> Result<Self, Self::Error> {
        let count = |key: &str| match data.get(key) {
            Some(value) => int_value(value).ok_or_else(|| format!("invalid token count: {key}")),
            // Historical records may be missing one or more counters.
            None => Ok(0),
        };
        Ok(Self {
            input_tokens: count("input_tokens")?,
            output_tokens: count("output_tokens")?,
            cache_read_tokens: count("cache_read_tokens")?,
        })
    }
}

impl TokenUsage {
    /// Keep extension fields in existing session and worker records.
    pub fn write_counters(&self, data: &mut JsonMap) {
        data.insert("input_tokens".into(), self.input_tokens.into());
        data.insert("output_tokens".into(), self.output_tokens.into());
        data.insert("cache_read_tokens".into(), self.cache_read_tokens.into());
    }

    /// Reject the whole sample if any model counter is invalid or overflows.
    pub fn accumulate_for(&self, usage: &mut JsonMap, model: &str) -> Result<(), String> {
        if let Some(row) = usage.get_mut(model) {
            let data = row.as_object_mut().ok_or("invalid model usage row")?;
            TokenUsage::try_from(&*data)?
                .checked_add(self)
                .ok_or("model token count exceeds supported range")?
                .write_counters(data);
        } else {
            let mut data = JsonMap::new();
            self.write_counters(&mut data);
            usage.insert(model.into(), Value::Object(data));
        }
        Ok(())
    }
}

pub fn accumulate_usage(
    usage: &mut JsonMap,
    model: &str,
    input_tokens: i64,
    output_tokens: i64,
    cache_read_tokens: i64,
) {
    let delta = TokenUsage {
        input_tokens,
        output_tokens,
        cache_read_tokens,
    };
    if let Err(error) = delta.accumulate_for(usage, model) {
        log::warn!("Cannot accumulate model usage: {error}");
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct CacheCostParams {
    pub cache_creation_tokens: i64,
    pub cache_creation_factor: f64,
    pub cache_read_tokens: i64,
    pub cache_read_factor: f64,
}
impl Default for CacheCostParams {
    fn default() -> Self {
        Self {
            cache_creation_tokens: 0,
            cache_creation_factor: 1.25,
            cache_read_tokens: 0,
            cache_read_factor: 0.1,
        }
    }
}

/// Validate persisted billing data before sending rows to display and
/// accounting routines. Invalid integer or float conversions are recoverable
/// session errors, not a reason to unwind the terminal process.
pub fn try_cache_cost_params(usage: Option<&JsonMap>) -> Result<CacheCostParams, String> {
    let Some(usage) = usage else {
        return Ok(CacheCostParams::default());
    };
    let float = |key: &str, fallback: f64| match usage.get(key) {
        Some(value) => coerce_json_float(value)
            .filter(|n| n.is_finite())
            .ok_or_else(|| format!("invalid usage {key}")),
        None => Ok(fallback),
    };
    let int = |key: &str| match usage.get(key).filter(|v| crate::model_mapper::truthy(v)) {
        Some(value) => int_value(value).ok_or_else(|| format!("invalid usage {key}")),
        None => Ok(0),
    };
    Ok(CacheCostParams {
        cache_creation_tokens: int("cache_creation")?,
        cache_creation_factor: float("cache_creation_factor", 1.25)?,
        cache_read_tokens: int("cache_read")?,
        cache_read_factor: float("cache_read_factor", 0.1)?,
    })
}

/// Compatibility entry point for callers displaying normalized rows.
pub fn cache_cost_params(usage: Option<&JsonMap>) -> CacheCostParams {
    try_cache_cost_params(usage).unwrap_or_else(|error| {
        log::warn!("Invalid cache billing data: {error}");
        CacheCostParams::default()
    })
}

pub fn input_cost_with_cache(input_tokens: i64, input_price: f64, params: CacheCostParams) -> f64 {
    let total_tokens = input_tokens.max(0);
    let read_tokens = params.cache_read_tokens.clamp(0, total_tokens);
    let creation_tokens = params
        .cache_creation_tokens
        .clamp(0, total_tokens - read_tokens);
    let regular_tokens = total_tokens - read_tokens - creation_tokens;
    (regular_tokens as f64
        + creation_tokens as f64 * params.cache_creation_factor
        + read_tokens as f64 * params.cache_read_factor)
        * input_price
        / 1_000_000.0
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn token_counts_do_not_saturate_out_of_range_json_numbers() {
        assert_eq!(int_value(&json!(i64::MAX)), Some(i64::MAX));
        assert_eq!(int_value(&json!(i64::MIN)), Some(i64::MIN));
        assert_eq!(int_value(&json!(-1.75)), Some(-1));
        for raw in [
            "9223372036854775808",
            "-9223372036854775809",
            "1e90",
            "-1e90",
        ] {
            assert_eq!(
                int_value(&serde_json::from_str(raw).unwrap()),
                None,
                "{raw}"
            );
        }
    }

    #[test]
    fn accumulation_preserves_every_field_when_a_late_counter_overflows() {
        let mut usage = json!({"model":{"input_tokens": 8,"output_tokens": i64::MAX,"tag": 23}});
        let original = usage.clone();
        let delta = TokenUsage {
            input_tokens: 4,
            output_tokens: 1,
            cache_read_tokens: 0,
        };
        assert!(delta
            .accumulate_for(usage.as_object_mut().unwrap(), "model")
            .is_err());
        assert_eq!(usage, original);
    }
    #[test]
    fn provider_counts_and_cache_factors_accept_unicode_digits_and_separators() {
        let usage = json!({
            "input_tokens": "  ١_٢٣٤ ",
            "completion_tokens": "１０",
            "cache_read": "१_००",
            "cache_read_factor": "０.１_５",
            "cache_creation": "１_０",
            "cache_creation_factor": "١.٢٥",
        });
        assert_eq!(usage_parts(usage.as_object()), (1234, 10));
        assert_eq!(cache_read_part(usage.as_object()), 100);
        let params = cache_cost_params(usage.as_object());
        assert_eq!(
            (params.cache_creation_tokens, params.cache_read_tokens),
            (10, 100)
        );
        assert_eq!(
            (params.cache_creation_factor, params.cache_read_factor),
            (1.25, 0.15)
        );
        assert_eq!(
            usage_parts(json!({"input": "②", "prompt_tokens": 8}).as_object()),
            (8, 0)
        );
    }

    #[test]
    fn usage_fallbacks_and_clamping() {
        assert_eq!(usage_parts(None), (0, 0));
        assert_eq!(usage_parts(json!({"total":7}).as_object()), (7, 0));
        assert_eq!(
            usage_parts(json!({"total":7,"input_tokens":"bad","input":" 4 "}).as_object()),
            (4, 3)
        );
        assert_eq!(
            usage_parts(json!({"total_tokens":2,"output":5}).as_object()),
            (0, 5)
        );
        assert_eq!(
            cache_read_part(json!({"cache_read":0,"cached_tokens":"1_001"}).as_object()),
            1001
        );
        let mut usage = JsonMap::new();
        accumulate_usage(&mut usage, "m", 1, 2, 3);
        accumulate_usage(&mut usage, "m", 4, 5, 6);
        assert_eq!(
            usage["m"],
            json!({"input_tokens":5,"output_tokens":7,"cache_read_tokens":9})
        );
        let params = cache_cost_params(json!({"cache_creation":80,"cache_read":60}).as_object());
        assert_eq!(input_cost_with_cache(100, 1_000_000.0, params), 56.0);
        assert_eq!(input_cost_with_cache(-1, 1_000_000.0, params), 0.0);
    }
}
