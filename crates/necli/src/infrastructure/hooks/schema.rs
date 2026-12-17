use crate::core::{
    model_mapper::{value_text, string_repr, truthy},
    models::primitives::JsonMap,
};
use indexmap::IndexMap;
use serde_json::Value;

pub type HookType = String;

#[derive(Clone, Debug, PartialEq)]
pub struct HookSpec {
    pub r#type: HookType,
    pub command: String,
    pub url: String,
    pub if_: Option<String>,
    pub timeout: f64,
    pub is_async: bool,
    pub headers: IndexMap<String, String>,
}

impl Default for HookSpec {
    fn default() -> Self {
        Self {
            r#type: "command".to_owned(),
            command: String::new(),
            url: String::new(),
            if_: None,
            timeout: 30.0,
            is_async: false,
            headers: IndexMap::new(),
        }
    }
}
impl HookSpec {
    pub fn from_dict(d: &JsonMap) -> Result<Self, String> {
        let hook_type = d
            .get("type")
            .map(value_text)
            .unwrap_or_else(|| "command".to_owned());
        if !matches!(hook_type.as_str(), "command" | "http") {
            return Err(format!(
                "unsupported hook type: {}",
                string_repr(&hook_type)
            ));
        }
        let mut timeout = match d.get("timeout") {
            Some(Value::String(s)) => s.trim().parse::<f64>().unwrap_or(30.0),
            Some(Value::Bool(b)) => i32::from(*b) as f64,
            Some(n) => n.as_f64().unwrap_or(30.0),
            None => 30.0,
        };
        if timeout <= 0.0 {
            timeout = 30.0;
        }
        let headers = d
            .get("headers")
            .and_then(Value::as_object)
            .into_iter()
            .flatten()
            .map(|(k, v)| (k.to_owned(), value_text(v)))
            .collect();
        Ok(Self {
            r#type: hook_type,
            command: d.get("command").map(value_text).unwrap_or_default(),
            url: d.get("url").map(value_text).unwrap_or_default(),
            if_: d.get("if").filter(|v| truthy(v)).map(value_text),
            timeout,
            is_async: d.get("async").is_some_and(truthy),
            headers,
        })
    }

    pub fn validate(&self) -> Result<(), String> {
        if self.r#type == "command" && self.command.trim().is_empty() {
            return Err("command hook requires non-empty 'command'".into());
        }
        if self.r#type == "http" && self.url.trim().is_empty() {
            return Err("http hook requires non-empty 'url'".into());
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct HookMatcher {
    pub matcher: String,
    pub hooks: Vec<HookSpec>,
}
impl Default for HookMatcher {
    fn default() -> Self {
        Self {
            matcher: "*".into(),
            hooks: vec![],
        }
    }
}
impl HookMatcher {
    pub fn from_dict(d: &JsonMap) -> Result<Self, String> {
        let hooks = d
            .get("hooks")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .map(|v| HookSpec::from_dict(v.as_object().ok_or("Expected hook object")?))
            .collect::<Result<Vec<_>, String>>()?;
        Ok(Self {
            matcher: d
                .get("matcher")
                .filter(|v| truthy(v))
                .map(value_text)
                .unwrap_or_else(|| "*".into()),
            hooks,
        })
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct HookOutcome {
    pub blocked: bool,
    pub block_reason: String,
    pub additional_context: Vec<String>,
    pub system_messages: Vec<String>,
    pub stop: bool,
}

impl HookOutcome {
    pub fn context_text(&self) -> String {
        self.additional_context
            .iter()
            .filter(|s| !s.trim().is_empty())
            .map(String::as_str)
            .collect::<Vec<_>>()
            .join("\n")
    }
}
