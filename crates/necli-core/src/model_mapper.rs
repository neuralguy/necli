use super::json_parser::loads_lenient;
use super::models::{
    agent::TokenUsage, messages::ModelMessage, primitives::JsonMap, tools::ToolCall,
};
use regex::Regex;
use serde_json::{Number, Value};
use std::fmt::Write;
use std::sync::LazyLock;
use uuid::Uuid;

pub fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// Format short diagnostic strings with quoted, escaped representations rather than Rust Debug escaping.
pub fn string_repr(s: &str) -> String {
    static NONPRINT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}]").unwrap());
    let quote = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut result = String::with_capacity(s.len() + 2);
    result.push(quote);
    for c in s.chars() {
        match c {
            '\t' => result.push_str("\\t"),
            '\n' => result.push_str("\\n"),
            '\r' => result.push_str("\\r"),
            _ if c == quote || c == '\\' => {
                result.push('\\');
                result.push(c);
            }
            _ if c.is_ascii_graphic() || c == ' ' => result.push(c),
            _ if NONPRINT.is_match(c.encode_utf8(&mut [0; 4])) => {
                let code = c as u32;
                if code <= 255 {
                    write!(&mut result, "\\x{code:02x}").unwrap();
                } else if code <= 65535 {
                    write!(&mut result, "\\u{code:04x}").unwrap();
                } else {
                    write!(&mut result, "\\U{code:08x}").unwrap();
                }
            }
            _ => result.push(c),
        }
    }
    result.push(quote);
    result
}

/// Format a float using its shortest round-tripping decimal representation.
/// The JSON encoder rounds ties to even but uses decimal notation one decade
/// longer and does not pad small exponents to two digits.
pub fn float_text(value: f64) -> String {
    let repr = serde_json::to_string(&value).expect("serializing a float into a string");
    if let Some((digits, exponent)) = repr.split_once('e') {
        if let Ok(exp) = exponent.parse::<i32>() {
            return format!("{digits}e{exp:+03}");
        }
    }
    if let Some(fraction) = repr.trim_start_matches('-').strip_prefix("0.0000") {
        let digits = fraction.trim_start_matches('0');
        if !digits.is_empty() {
            let sign = if value.is_sign_negative() { "-" } else { "" };
            let exp = 5 + fraction.len() - digits.len();
            let point = if digits.len() > 1 { "." } else { "" };
            return format!("{sign}{}{point}{}e-{exp:02}", &digits[..1], &digits[1..]);
        }
    }
    repr
}

fn number_text(n: &Number) -> String {
    if n.is_f64() {
        return float_text(n.as_f64().unwrap());
    }
    n.to_string()
}

fn render(value: &Value, repr: bool, sort_keys: bool) -> String {
    match value {
        Value::Null if repr => "None".into(),
        Value::Bool(v) if repr => {
            if *v {
                "True".into()
            } else {
                "False".into()
            }
        }
        Value::Number(n) => number_text(n),
        Value::String(s) if repr => string_repr(s),
        Value::Array(values) => format!(
            "[{}]",
            values
                .iter()
                .map(|v| render(v, repr, sort_keys))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Value::Object(map) => {
            let mut entries: Vec<_> = map.iter().collect();
            if sort_keys {
                entries.sort_unstable_by(|a, b| a.0.cmp(b.0));
            }
            let inner = entries
                .into_iter()
                .map(|(k, v)| {
                    let key = if repr {
                        string_repr(k)
                    } else {
                        serde_json::to_string(k).unwrap()
                    };
                    format!("{}: {}", key, render(v, repr, sort_keys))
                })
                .collect::<Vec<_>>()
                .join(", ");
            format!("{{{inner}}}")
        }
        _ => value.to_string(),
    }
}

pub fn value_repr(value: &Value) -> String {
    render(value, true, false)
}
pub fn value_text(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        _ => value_repr(value),
    }
}

/// Non-ASCII JSON with the original default separators, including nested values.
pub fn json_dumps(value: &Value, sort_keys: bool) -> String {
    render(value, false, sort_keys)
}

pub fn content_to_text(content: &Value) -> String {
    match content {
        Value::String(s) => s.clone(),
        Value::Array(parts) => parts
            .iter()
            .filter_map(|part| part.as_str().or_else(|| part.get("text")?.as_str()))
            .collect(),
        Value::Null => String::new(),
        _ => value_text(content),
    }
}

pub fn map_model_message(result: &JsonMap) -> Result<ModelMessage, String> {
    let mut tool_calls = Vec::new();
    if let Some(values) = result.get("tool_calls").filter(|v| truthy(v)) {
        let calls = values.as_array().ok_or("tool_calls must be a sequence")?;
        for entry in calls {
            let call = entry.as_object().ok_or("tool call must be an object")?;
            let args = match call.get("args").or_else(|| call.get("arguments")) {
                None => Value::Object(JsonMap::new()),
                Some(Value::String(s)) => {
                    loads_lenient(s).map_err(|e| super::json_parser::decode_error_text(s, &e))?
                }
                Some(value) => value.clone(),
            };
            let command = args
                .get("command")
                .and_then(Value::as_str)
                .map(str::to_owned)
                .unwrap_or_else(|| json_dumps(&args, false));
            let Value::Object(args) = args else {
                return Err("tool arguments must be an object".into());
            };
            let tool_name = call
                .get("name")
                .and_then(Value::as_str)
                .ok_or("'name'")?
                .to_owned();
            let id = call
                .get("id")
                .filter(|v| truthy(v))
                .map(value_text)
                .unwrap_or_else(|| format!("call_{}", &Uuid::new_v4().simple().to_string()[..16]));
            tool_calls.push(ToolCall {
                command,
                tool_name,
                args,
                id,
            });
        }
    }
    let content = result
        .get("text")
        .filter(|v| truthy(v))
        .cloned()
        .unwrap_or_else(|| Value::from(""));
    Ok(ModelMessage {
        role: "assistant".into(),
        content,
        tool_calls,
        ..Default::default()
    })
}

pub fn map_token_usage(value: &JsonMap) -> TokenUsage {
    let get = |keys: &[&str]| {
        keys.iter()
            .filter_map(|k| value.get(*k))
            .find(|v| truthy(v))
            .and_then(super::models::usage::int_value)
            .unwrap_or_default()
    };
    TokenUsage {
        input_tokens: get(&["input", "input_tokens", "prompt_tokens"]),
        output_tokens: get(&["output", "output_tokens", "completion_tokens"]),
        cache_read_tokens: get(&["cache_read", "cache_read_input_tokens", "cache_read_tokens"]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_preserve_exponent_thresholds_rounding_ties_and_signed_zero() {
        for (number, expected) in [
            (0.0001, "0.0001"),
            (-0.0000123, "-1.23e-05"),
            (1e-6, "1e-06"),
            (1e16, "1e+16"),
            // The first representable value above 2^50 is an exact tie.
            (2_f64.powi(50) + 0.25, "1125899906842624.2"),
            (-0.0, "-0.0"),
        ] {
            assert_eq!(float_text(number), expected);
        }
    }
    use serde_json::json;
    #[test]
    fn text_extraction_handles_mixed_data() {
        assert_eq!(
            content_to_text(&json!([{"text":"a"},true,"b",{"text":2},{"other":"discarded"}])),
            "ab"
        );
        assert_eq!(
            content_to_text(&json!({"test":[true,null,"'abc'"]})),
            r#"{'test': [True, None, "'abc'"]}"#
        );
        assert_eq!(content_to_text(&Value::Null), "");
        assert_eq!(
            json_dumps(&json!({"z":[1.0,1e-5,1e20],"a":{"b":1,"a":"é"}}), true),
            r#"{"a": {"a": "é", "b": 1}, "z": [1.0, 1e-05, 1e+20]}"#
        );
    }
    #[test]
    fn map_keeps_ids_fixes_json_and_falls_back_to_native_json() {
        let result = json!({"text":"answer","tool_calls":[
            {"name":"shell","arguments":r#"{"command":"a\q"}"#,"id":"x"},
            {"name":"write","args":{"path":"ß","value":[1,"hello"]}}
        ]});
        let mapped = map_model_message(result.as_object().unwrap()).unwrap();
        assert_eq!(mapped.role, "assistant");
        assert_eq!(mapped.tool_calls[0].command, "aq");
        assert_eq!(mapped.tool_calls[0].id, "x");
        assert!(mapped.tool_calls[1].id.starts_with("call_"));
        assert_eq!(mapped.tool_calls[1].id.len(), 21);
        assert_eq!(
            mapped.tool_calls[1].command,
            r#"{"path": "ß", "value": [1, "hello"]}"#
        );
        let counts = json!({"input":0,"input_tokens":10,"prompt_tokens":12,"cache_read":3,"completion_tokens":1});
        assert_eq!(
            map_token_usage(counts.as_object().unwrap()),
            TokenUsage {
                input_tokens: 10,
                output_tokens: 1,
                cache_read_tokens: 3
            }
        );
    }
}
