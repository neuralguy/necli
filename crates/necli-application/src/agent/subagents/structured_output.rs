use crate::core::model_mapper::{value_repr, string_repr, truthy};
use jsonschema::{
    error::{TypeKind, ValidationErrorKind as Error},
    Draft, Retrieve, Uri, ValidationError, Validator,
};
use serde_json::Value;

struct NoRetrieval;
impl Retrieve for NoRetrieval {
    fn retrieve(
        &self,
        uri: &Uri<String>,
    ) -> Result<Value, Box<dyn std::error::Error + Send + Sync>> {
        Err(format!("Unresolvable: {}", uri.as_str()).into())
    }
}
pub fn response_validator(schema: &Value) -> Result<Validator, String> {
    let draft = match schema.get("$schema") {
        None => Draft::Draft202012,
        Some(url) => match url.as_str().unwrap_or("").trim_end_matches('#') {
            "https://json-schema.org/draft/2020-12/schema" => Draft::Draft202012,
            "https://json-schema.org/draft/2019-09/schema" => Draft::Draft201909,
            "http://json-schema.org/draft-07/schema" => Draft::Draft7,
            "http://json-schema.org/draft-06/schema" => Draft::Draft6,
            "http://json-schema.org/draft-04/schema" => Draft::Draft4,
            _ => return Err("Unsupported JSON Schema dialect".into()),
        },
    };
    if schema == false {
        return Err("The false schema does not accept any response".into());
    }
    let validator = jsonschema::options()
        .with_draft(draft)
        .with_retriever(NoRetrieval)
        .should_validate_formats(false)
        .build(schema)
        .map_err(|e| describe(&e))?;
    if schema.get("type").is_some_and(|t| t == "object")
        && schema.get("$ref").is_none()
        && schema.get("additionalProperties") == Some(&Value::Bool(false))
        && !schema.get("patternProperties").is_some_and(truthy)
    {
        let mut forbidden: Vec<_> = schema
            .get("required")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
            .filter_map(Value::as_str)
            .filter(|k| {
                schema
                    .get("properties")
                    .and_then(|props| props.get(*k))
                    .is_none()
            })
            .collect();
        if !forbidden.is_empty() {
            forbidden.sort_unstable();
            forbidden.dedup();
            return Err(format!(
                "Required properties are forbidden by additionalProperties: {}",
                forbidden.join(", ")
            ));
        }
    }
    Ok(validator)
}

fn describe(error: &ValidationError<'_>) -> String {
    let instance = value_repr(&error.instance);
    match &error.kind {
        Error::Type {
            kind: TypeKind::Single(t),
        } => format!("{instance} is not of type '{t}'"),
        Error::Type {
            kind: TypeKind::Multiple(types),
        } => format!(
            "{instance} is not of type {}",
            types
                .iter()
                .map(|t| format!("'{t}'"))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        Error::Required { property } => format!("{} is a required property", value_repr(property)),
        Error::Enum { options } => format!("{instance} is not one of {}", value_repr(options)),
        Error::Constant { expected_value } => format!("{} was expected", value_repr(expected_value)),
        Error::AdditionalProperties { unexpected } => {
            let mut keys = unexpected.clone();
            keys.sort();
            let names = keys
                .iter()
                .map(|k| string_repr(k))
                .collect::<Vec<_>>()
                .join(", ");
            format!(
                "Additional properties are not allowed ({names} {} unexpected)",
                if keys.len() == 1 { "was" } else { "were" }
            )
        }
        Error::Minimum { limit } => format!("{instance} is less than the minimum of {limit}"),
        Error::Maximum { limit } => format!("{instance} is greater than the maximum of {limit}"),
        Error::MinLength { .. } | Error::MinItems { .. } => format!("{instance} is too short"),
        Error::MaxLength { .. } | Error::MaxItems { .. } => format!("{instance} is too long"),
        Error::Pattern { pattern } => format!("{instance} does not match {}", string_repr(pattern)),
        Error::AnyOf { .. } | Error::OneOfNotValid { .. } => {
            format!("{instance} is not valid under any of the given schemas")
        }
        _ => error.to_string(),
    }
}
fn json_path(instance: &Value, error: &ValidationError<'_>) -> String {
    let mut path = String::from("$");
    let mut value = instance;
    for key in error.instance_path.as_str().split('/').skip(1) {
        let key = key.replace("~1", "/").replace("~0", "~");
        if value.is_array() {
            path.push_str(&format!("[{key}]"));
            value = value
                .get(key.parse::<usize>().unwrap_or(usize::MAX))
                .unwrap_or(&Value::Null);
        } else {
            if key
                .chars()
                .next()
                .is_some_and(|c| c == '_' || c.is_ascii_alphabetic())
                && key.chars().all(|c| c == '_' || c.is_ascii_alphanumeric())
            {
                path.push('.');
                path.push_str(&key);
            } else {
                path.push_str(&format!(
                    "['{}']",
                    key.replace('\\', "\\\\").replace('\'', "\\'")
                ))
            }
            value = value.get(&key).unwrap_or(&Value::Null);
        }
    }
    path
}
fn decode_error(text: &str, e: &serde_json::Error) -> String {
    let line = e.line().max(1);
    let pos = if e.is_eof() {
        text.chars().count()
    } else {
        let prefix: usize = text
            .split_inclusive('\n')
            .take(line - 1)
            .map(str::len)
            .sum();
        let byte = prefix + e.column().saturating_sub(1);
        text.char_indices().take_while(|(i, _)| *i < byte).count()
    };
    let column = pos + 1
        - text
            .split_inclusive('\n')
            .take(line - 1)
            .map(|s| s.chars().count())
            .sum::<usize>();
    let original = e.to_string();
    let message = if matches!(text.trim(), "NaN" | "Infinity" | "-Infinity")
        || original.contains("number out of range")
    {
        return "Out of range float values are not JSON compliant".into();
    } else if original.contains("key must be a string")
        || original.contains("EOF while parsing an object")
    {
        "Expecting property name enclosed in double quotes"
    } else if original.contains("trailing characters") {
        "Extra data"
    } else if original.contains("expected ':'") {
        "Expecting ':' delimiter"
    } else if original.contains("expected ','") {
        "Expecting ',' delimiter"
    } else if original.contains("EOF while parsing a string") {
        "Unterminated string starting at"
    } else {
        "Expecting value"
    };
    format!("{message}: line {line} column {column} (char {pos})")
}

pub struct StructuredOutputGuard {
    pub validator: Validator,
    pub pending_message: Option<String>,
    pub output: Value,
    pub failures: i64,
}
impl StructuredOutputGuard {
    pub fn new(validator: Validator) -> Self {
        Self {
            validator,
            pending_message: None,
            output: Value::Null,
            failures: 0,
        }
    }
    pub fn should_continue(&mut self, text: &str, called_tools: bool) -> Result<bool, String> {
        if called_tools {
            return Ok(true);
        }
        let issue = match serde_json::from_str::<Value>(text) {
            Err(e) => format!("Invalid JSON: {}", decode_error(text, &e)),
            Ok(output) => {
                let issue = self
                    .validator
                    .iter_errors(&output)
                    .min_by_key(|e| {
                        (
                            e.instance_path.as_str().matches('/').count(),
                            matches!(e.kind, Error::AnyOf { .. } | Error::OneOfNotValid { .. }),
                        )
                    })
                    .map(|e| format!("{}: {}", json_path(&output, &e), describe(&e)));
                match issue {
                    None => {
                        self.output = output;
                        return Ok(false);
                    }
                    Some(issue) => issue,
                }
            }
        };
        self.failures += 1;
        let issue: String = issue.chars().take(1000).collect();
        if self.failures >= 5 {
            return Err(format!(
                "Structured output failed validation after {} attempts: {issue}",
                self.failures
            ));
        }
        self.pending_message=Some(format!("Return a single JSON value matching the response schema, without Markdown fences. Validation error: {issue}"));
        Ok(true)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn bounded_corrections_and_success() {
        let mut guard =
            StructuredOutputGuard::new(response_validator(&json!({"type":"integer"})).unwrap());
        assert!(guard.should_continue("no", true).unwrap());
        assert_eq!(guard.failures, 0);
        for _ in 0..4 {
            assert!(guard.should_continue("false", false).unwrap())
        }
        assert_eq!(guard.should_continue("false",false).unwrap_err(),"Structured output failed validation after 5 attempts: $: False is not of type 'integer'");
        let mut guard = StructuredOutputGuard::new(
            response_validator(&json!({"type":"object","properties":{"a":{"type":"number"}}}))
                .unwrap(),
        );
        assert!(!guard.should_continue(r#"{"a":3}"#, false).unwrap());
        assert_eq!(guard.output, json!({"a":3}));
        assert!(response_validator(
            &json!({"type":"object","additionalProperties":false,"required":["z","a"]})
        )
        .is_err());
    }
}
