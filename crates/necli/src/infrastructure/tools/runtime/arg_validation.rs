use crate::core::{
    json_parser::{loads_strict, parse_decimal_integer},
    model_mapper::{value_repr, value_text, string_repr},
    models::{primitives::JsonMap, tools::ToolDescriptor},
};
use indexmap::IndexMap;
use jsonschema::{
    error::{TypeKind, ValidationErrorKind as Kind},
    ValidationError, Validator,
};
use parking_lot::Mutex;
use serde_json::Value;
use std::cmp::{Ordering, Reverse};
use std::sync::{Arc, LazyLock};

fn _schema_accepts(schema: &Value, json_type: &str) -> bool {
    schema["type"] == json_type
        || ["anyOf", "oneOf"]
            .iter()
            .flat_map(|key| schema[*key].as_array().into_iter().flatten())
            .any(|variant| variant["type"] == json_type)
}

fn _remove_optional_nulls(args: &mut JsonMap, schema: &Value) {
    let properties = &schema["properties"];
    let required = schema["required"].as_array();
    args.retain(|key, value| {
        let property = &properties[key.as_str()];
        if !property.is_object() {
            return true;
        }
        if !required.is_some_and(|names| names.iter().any(|name| name == key.as_str())) {
            if value.is_null() {
                return false;
            }
            if value == "null"
                && (property["type"] != "string"
                    || property["enum"]
                        .as_array()
                        .is_some_and(|choices| !choices.iter().any(|choice| choice == "null")))
            {
                return false;
            }
        }
        match value {
            Value::Object(child) => _remove_optional_nulls(child, property),
            Value::Array(children) if property["items"].is_object() => {
                for child in children.iter_mut().filter_map(Value::as_object_mut) {
                    _remove_optional_nulls(child, &property["items"]);
                }
            }
            _ => {}
        }
        true
    });
}

fn _parse_stringified_container(value: &str, schema: &Value) -> Option<Value> {
    // Text arguments such as file contents commonly start with a bracket.
    // Never parse a second JSON document for a string-only field.
    match value.as_bytes().first() {
        Some(b'[') if _schema_accepts(schema, "array") => {
            loads_strict(value).ok().filter(Value::is_array)
        }
        Some(b'{') if _schema_accepts(schema, "object") => {
            loads_strict(value).ok().filter(Value::is_object)
        }
        _ => None,
    }
}

fn _unwrap_stringified_json(args: &mut JsonMap, schema: &Value) {
    for (key, value) in args {
        let property = &schema["properties"][key.as_str()];
        if !property.is_object() {
            continue;
        }
        if let Some(parsed) = value
            .as_str()
            .and_then(|s| _parse_stringified_container(s, property))
        {
            *value = parsed;
        }
        match value {
            Value::Object(child) => _unwrap_stringified_json(child, property),
            Value::Array(children) if property["items"].is_object() => {
                for child in children.iter_mut().filter_map(Value::as_object_mut) {
                    _unwrap_stringified_json(child, &property["items"]);
                }
            }
            _ => {}
        }
    }
}

fn _coerce_scalar_strings(value: &mut Value, schema: &Value) {
    match value {
        Value::String(text) if schema["type"] == "integer" => {
            if let Some(n) = parse_decimal_integer(text) {
                *value = n;
            }
        }
        Value::String(s) if schema["type"] == "boolean" => {
            if s.eq_ignore_ascii_case("true") {
                *value = true.into()
            } else if s.eq_ignore_ascii_case("false") {
                *value = false.into()
            }
        }
        Value::Object(children) if schema["properties"].is_object() => {
            for (name, item) in children {
                _coerce_scalar_strings(item, &schema["properties"][name.as_str()]);
            }
        }
        Value::Array(children) if schema["items"].is_object() => {
            for item in children {
                _coerce_scalar_strings(item, &schema["items"]);
            }
        }
        _ => {}
    }
}

fn _apply_defaults(args: &mut JsonMap, schema: &Value, prepared: &PreparedValidator) {
    let Some(properties) = schema["properties"].as_object() else {
        return;
    };
    for (name, property) in properties {
        if !property.is_object() {
            continue;
        }
        let Some(value) = args.get_mut(name) else {
            if let Some(default) = property.get("default") {
                if !default.is_null()
                    || prepared.validator.is_err()
                    || prepared.accepts_null(property)
                {
                    args.insert(name.clone(), default.clone());
                }
            }
            continue;
        };
        match value {
            Value::Object(child) if property["properties"].is_object() => {
                _apply_defaults(child, property, prepared)
            }
            Value::Array(children) if property["items"]["properties"].is_object() => {
                for item in children.iter_mut().filter_map(Value::as_object_mut) {
                    _apply_defaults(item, &property["items"], prepared);
                }
            }
            _ => {}
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Ord, PartialOrd)]
enum Part {
    Name(String),
    Index(usize),
}
#[derive(Debug)]
struct Problem {
    path: Vec<Part>,
    message: String,
    missing: Vec<String>,
}
impl Problem {
    fn json_path(&self) -> String {
        let mut path = "$".to_string();
        for part in &self.path {
            match part {
                Part::Index(index) => path.push_str(&format!("[{index}]")),
                Part::Name(name)
                    if name
                        .chars()
                        .next()
                        .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
                        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') =>
                {
                    path.push('.');
                    path.push_str(name);
                }
                Part::Name(name) => path.push_str(&format!(
                    "['{}']",
                    name.replace('\\', "\\\\").replace('\'', "\\'")
                )),
            }
        }
        path
    }
}

fn _nonblank_error(args: &JsonMap, fields: &[String]) -> Option<Problem> {
    for field in fields {
        let mut path = vec![Part::Name(field.clone())];
        match args.get(field) {
            Some(Value::Array(items)) => {
                let Some(index) = items
                    .iter()
                    .position(|v| v.as_str().is_some_and(|s| s.trim().is_empty()))
                else {
                    continue;
                };
                path.push(Part::Index(index));
            }
            Some(Value::String(s)) if s.trim().is_empty() => {}
            _ => continue,
        }
        return Some(Problem {
            path,
            message: "must contain a non-whitespace character".into(),
            missing: vec![],
        });
    }
    None
}

fn _error_descriptions(error: &Problem, schema: &Value) -> Vec<String> {
    fn description(schema: &Value) -> Option<String> {
        schema["description"]
            .as_str()
            .filter(|s| !s.is_empty())
            .map(str::to_string)
    }
    let mut property = schema;
    for part in &error.path {
        property = match part {
            Part::Name(name) => &property["properties"][name.as_str()],
            Part::Index(_) => &property["items"],
        }
    }
    if !error.missing.is_empty() {
        error
            .missing
            .iter()
            .filter_map(|name| description(&property["properties"][name.as_str()]))
            .collect()
    } else {
        description(property).into_iter().collect()
    }
}

// Retain keyword order, scalar type, signed zero, and exact integer digits
// when caching validators.
fn _schema_key(schema: &JsonMap) -> String {
    serde_json::to_string(schema).expect("JSON map serialization")
}
pub struct PreparedValidator {
    pub schema: Value,
    validator: Result<Validator, String>,
    nullable: Mutex<IndexMap<String, bool>>,
}
impl PreparedValidator {
    fn accepts_null(&self, property: &Value) -> bool {
        let key = property.to_string();
        let mut nullable = self.nullable.lock();
        *nullable.entry(key).or_insert_with(|| {
            let mut effective = property.clone();
            for key in ["$schema", "$id", "$defs", "definitions"] {
                if let Some(value) = self.schema.get(key) {
                    if effective.get(key).is_none() {
                        effective[key] = value.clone();
                    }
                }
            }
            jsonschema::validator_for(&effective).is_ok_and(|v| v.is_valid(&Value::Null))
        })
    }
}

/// jsonschema 0.35's integer fast paths still use binary64 for multipleOf and
/// for some mixed-width comparisons. An exact decimal spelling of the
/// same constraint selects its BigInt path. Only change the validator's
/// private input: keep the original schema for defaults and diagnostics.
fn exact_validator_schema(schema: &Value) -> Value {
    fn visit(schema: &mut Value) {
        let Some(node) = schema.as_object_mut() else {
            return;
        };
        for (key, value) in node {
            match key.as_str() {
                "multipleOf" | "minimum" | "maximum" | "exclusiveMinimum" | "exclusiveMaximum" => {
                    let Some(n) = value.as_number() else { continue };
                    let needs_exact = match key.as_str() {
                        "multipleOf" => n.as_i64().is_some_and(|i| i > 0),
                        _ => n.as_i128().is_some_and(|i| i.unsigned_abs() >= 1u128 << 53),
                    };
                    if needs_exact {
                        let decimal = format!("{n}.0").parse().expect("exact integral decimal");
                        *value = Value::Number(decimal);
                    }
                }
                "properties" | "patternProperties" | "dependentSchemas" | "dependencies"
                | "$defs" | "definitions" => {
                    if let Some(subschemas) = value.as_object_mut() {
                        subschemas.values_mut().for_each(visit);
                    }
                }
                "anyOf" | "oneOf" | "allOf" | "prefixItems" | "items" if value.is_array() => {
                    value.as_array_mut().unwrap().iter_mut().for_each(visit);
                }
                "items"
                | "additionalItems"
                | "contains"
                | "unevaluatedItems"
                | "propertyNames"
                | "additionalProperties"
                | "unevaluatedProperties"
                | "not"
                | "if"
                | "then"
                | "else"
                | "contentSchema" => visit(value),
                _ => {}
            }
        }
    }
    let mut exact = schema.clone();
    visit(&mut exact);
    exact
}

fn _build_validator(schema: Value) -> PreparedValidator {
    // Match FormatChecker(formats=["date"]): explicit format checking is limited to dates.
    let mut options = jsonschema::options()
        .should_validate_formats(true)
        .should_ignore_unknown_formats(true);
    for name in [
        "date-time",
        "duration",
        "email",
        "hostname",
        "idn-email",
        "idn-hostname",
        "ipv4",
        "ipv6",
        "iri",
        "iri-reference",
        "json-pointer",
        "regex",
        "relative-json-pointer",
        "time",
        "uri",
        "uri-reference",
        "uri-template",
        "uuid",
    ] {
        options = options.with_format(name, |_: &str| true);
    }
    let validator = options
        .build(&exact_validator_schema(&schema))
        .map_err(|e| _error_message(&e, &Value::Null));
    PreparedValidator {
        schema,
        validator,
        nullable: Mutex::default(),
    }
}

pub fn _prepare_validator(schema: &JsonMap) -> Arc<PreparedValidator> {
    static CACHE: LazyLock<Mutex<IndexMap<String, Arc<PreparedValidator>>>> =
        LazyLock::new(Mutex::default);
    let key = _schema_key(schema);
    let mut cache = CACHE.lock();
    let prepared = cache
        .shift_remove(&key)
        .unwrap_or_else(|| Arc::new(_build_validator(Value::Object(schema.clone()))));
    cache.insert(key, prepared.clone());
    if cache.len() > 128 {
        cache.shift_remove_index(0);
    }
    prepared
}

fn _error_message(error: &ValidationError<'_>, schema: &Value) -> String {
    let value = value_repr(&error.instance);
    let constraint = schema.pointer(error.schema_path.as_str());
    match &error.kind {
        Kind::AdditionalProperties { unexpected } | Kind::UnevaluatedProperties { unexpected } => {
            let mut keys = unexpected.clone();
            keys.sort();
            let rendered = keys
                .iter()
                .map(|name| string_repr(name))
                .collect::<Vec<_>>()
                .join(", ");
            let verb = if keys.len() == 1 { "was" } else { "were" };
            let kind = if matches!(error.kind, Kind::AdditionalProperties { .. }) {
                "Additional"
            } else {
                "Unevaluated"
            };
            format!("{kind} properties are not allowed ({rendered} {verb} unexpected)")
        }
        Kind::AnyOf { .. } | Kind::OneOfNotValid { .. } => {
            format!("{value} is not valid under any of the given schemas")
        }
        Kind::OneOfMultipleValid { .. } => {
            let mut matches = constraint
                .and_then(Value::as_array)
                .into_iter()
                .flatten()
                .filter(|s| {
                    jsonschema::validator_for(&exact_validator_schema(s))
                        .is_ok_and(|v| v.is_valid(&error.instance))
                })
                .map(value_repr)
                .collect::<Vec<_>>();
            if matches.len() > 1 {
                matches.rotate_left(1);
            }
            format!("{value} is valid under each of {}", matches.join(", "))
        }
        Kind::Constant { expected_value } => format!("{} was expected", value_repr(expected_value)),
        Kind::Contains => format!("{value} does not contain items matching the given schema"),
        Kind::Enum { options } => format!("{value} is not one of {}", value_repr(options)),
        Kind::ExclusiveMaximum { limit } => format!(
            "{value} is greater than or equal to the maximum of {}",
            value_repr(constraint.unwrap_or(limit))
        ),
        Kind::ExclusiveMinimum { limit } => format!(
            "{value} is less than or equal to the minimum of {}",
            value_repr(constraint.unwrap_or(limit))
        ),
        Kind::FalseSchema => format!("False schema does not allow {value}"),
        Kind::Format { format } => format!("{value} is not a {}", string_repr(format)),
        Kind::MaxItems { limit: 0 }
        | Kind::MaxLength { limit: 0 }
        | Kind::MaxProperties { limit: 0 } => format!("{value} is expected to be empty"),
        Kind::MaxItems { .. } | Kind::MaxLength { .. } => format!("{value} is too long"),
        Kind::MaxProperties { .. } => format!("{value} has too many properties"),
        Kind::Maximum { limit } => {
            format!(
                "{value} is greater than the maximum of {}",
                value_repr(constraint.unwrap_or(limit))
            )
        }
        Kind::MinItems { limit: 1 }
        | Kind::MinLength { limit: 1 }
        | Kind::MinProperties { limit: 1 } => format!("{value} should be non-empty"),
        Kind::MinItems { .. } | Kind::MinLength { .. } => format!("{value} is too short"),
        Kind::MinProperties { .. } => format!("{value} does not have enough properties"),
        Kind::Minimum { limit } => {
            format!(
                "{value} is less than the minimum of {}",
                value_repr(constraint.unwrap_or(limit))
            )
        }
        Kind::MultipleOf { multiple_of } => format!(
            "{value} is not a multiple of {}",
            constraint
                .map(value_repr)
                .unwrap_or_else(|| multiple_of.to_string())
        ),
        Kind::Not { schema } => format!("{value} should not be valid under {}", value_repr(schema)),
        Kind::Pattern { pattern } => format!("{value} does not match {}", string_repr(pattern)),
        Kind::PropertyNames { error } => _error_message(error, schema),
        Kind::Required { property } => format!("{} is a required property", value_repr(property)),
        Kind::Type { kind } => {
            let expected = match kind {
                TypeKind::Single(t) => format!("'{t}'"),
                TypeKind::Multiple(set) => constraint
                    .and_then(Value::as_array)
                    .map(|types| types.iter().map(value_repr).collect::<Vec<_>>().join(", "))
                    .unwrap_or_else(|| {
                        set.iter()
                            .map(|t| format!("'{t}'"))
                            .collect::<Vec<_>>()
                            .join(", ")
                    }),
            };
            format!("{value} is not of type {expected}")
        }
        Kind::UniqueItems => format!("{value} has non-unique elements"),
        Kind::Custom { message } => message.clone(),
        _ => error.to_string(),
    }
}

fn _path(instance: &Value, error: &ValidationError<'_>) -> Vec<Part> {
    let mut node = instance;
    error
        .instance_path
        .as_str()
        .split('/')
        .skip(1)
        .map(|part| {
            let key = part.replace("~1", "/").replace("~0", "~");
            if let Some(index) = node.is_array().then(|| key.parse::<usize>().ok()).flatten() {
                node = &node[index];
                Part::Index(index)
            } else {
                node = &node[key.as_str()];
                Part::Name(key)
            }
        })
        .collect()
}

fn _relevance(
    error: &ValidationError<'_>,
    instance: &Value,
    schema: &Value,
) -> (Reverse<usize>, Vec<Part>, bool, bool) {
    let weak = matches!(
        error.kind,
        Kind::AnyOf { .. } | Kind::OneOfNotValid { .. } | Kind::OneOfMultipleValid { .. }
    );
    let path = _path(instance, error);
    let at = error
        .schema_path
        .as_str()
        .rsplit_once('/')
        .map_or("", |(parent, _)| parent);
    let matches_type = |kind: &Value| match kind.as_str() {
        Some("object") => error.instance.is_object(),
        Some("array") => error.instance.is_array(),
        Some("string") => error.instance.is_string(),
        Some("number") => error.instance.is_number(),
        Some("integer") => error.instance.as_number().is_some_and(|n| {
            !n.as_str().contains(['.', 'e', 'E']) || n.as_f64().is_some_and(|v| v.fract() == 0.0)
        }),
        Some("boolean") => error.instance.is_boolean(),
        Some("null") => error.instance.is_null(),
        _ => false,
    };
    let matches = schema
        .pointer(at)
        .and_then(|schema| schema.get("type"))
        .is_some_and(|kind| {
            matches_type(kind)
                || kind
                    .as_array()
                    .is_some_and(|items| items.iter().any(matches_type))
        });
    (Reverse(path.len()), path, !weak, !matches)
}

fn best_match(validator: &Validator, instance: &Value, schema: &Value) -> Option<Problem> {
    let relevance = |e: &ValidationError<'_>| _relevance(e, instance, schema);
    let top = validator.iter_errors(instance).reduce(|best, next| {
        if relevance(&next).cmp(&relevance(&best)) == Ordering::Greater {
            next
        } else {
            best
        }
    })?;
    let mut error = &top;
    while let Kind::AnyOf { context } | Kind::OneOfNotValid { context } = &error.kind {
        let mut nested = context.iter().flatten().collect::<Vec<_>>();
        nested.sort_by_key(|e| relevance(e));
        if nested.is_empty() || nested.len() > 1 && relevance(nested[0]) == relevance(nested[1]) {
            break;
        }
        error = nested[0];
    }
    let mut missing = Vec::new();
    if let Kind::Required { property } = &error.kind {
        if let Some(names) = schema
            .pointer(error.schema_path.as_str())
            .and_then(Value::as_array)
        {
            missing.extend(
                names
                    .iter()
                    .filter_map(Value::as_str)
                    .filter(|name| error.instance.get(*name).is_none())
                    .map(str::to_string),
            );
        }
        if missing.is_empty() {
            missing.push(value_text(property));
        }
    }
    Some(Problem {
        path: _path(instance, error),
        message: _error_message(error, schema),
        missing,
    })
}

/// Validate data loaded from a file, without model argument coercion.
pub fn validate_json_value(value: &Value, schema: &JsonMap, label: &str) -> Result<(), String> {
    let prepared = _prepare_validator(schema);
    let validator = prepared
        .validator
        .as_ref()
        .map_err(|error| format!("Invalid schema for {label}: {error}"))?;
    if let Some(error) = best_match(validator, value, &prepared.schema) {
        return Err(format!(
            "Invalid {label} at {}: {}",
            error.json_path(),
            error.message
        ));
    }
    Ok(())
}

pub fn validate_and_normalize(
    tool_name: &str,
    args: &JsonMap,
    descriptor: Option<&ToolDescriptor>,
) -> (JsonMap, Option<String>) {
    if args.get("_invalid_json") == Some(&Value::Bool(true)) {
        let raw = args
            .get("_raw_args")
            .map(value_text)
            .unwrap_or_default()
            .chars()
            .take(500)
            .collect::<String>();
        let why = args
            .get("_parse_error")
            .map(value_text)
            .unwrap_or_else(|| "parse error".into());
        return (args.clone(),Some(format!(
            "Tool arguments for {tool_name} are not valid JSON: {why}. Raw arguments: {raw}. Re-emit the call with valid JSON escaping backslashes and quotes"
        )));
    }
    let Some(descriptor) = descriptor else {
        return (
            args.clone(),
            Some(format!(
                "No argument schema is registered for tool '{tool_name}'"
            )),
        );
    };
    let prepared = _prepare_validator(&descriptor.input_schema);
    let schema = &prepared.schema;
    let mut normalized = args.clone();
    _unwrap_stringified_json(&mut normalized, schema);
    _remove_optional_nulls(&mut normalized, schema);
    let mut instance = Value::Object(normalized);
    _coerce_scalar_strings(&mut instance, schema);
    let normalized = instance.as_object_mut().expect("top level is an object");
    _apply_defaults(normalized, schema, &prepared);
    let error = match &prepared.validator {
        Err(why) => Some(format!(
            "Invalid argument schema for tool '{tool_name}': {why}"
        )),
        Ok(validator) => {
            let normalized = instance.as_object().unwrap();
            let error = best_match(validator, &instance, schema)
                .or_else(|| _nonblank_error(normalized, &descriptor.nonblank_arguments));
            if let Some(error) = error {
                let mut message = format!(
                    "Invalid arguments for {tool_name} at {}: {}",
                    error.json_path(),
                    error.message
                );
                let descriptions = _error_descriptions(&error, schema);
                if !descriptions.is_empty() {
                    message.push_str(&format!(" Description: {}", descriptions.join(". ")))
                }
                Some(message)
            } else {
                descriptor
                    .argument_error
                    .as_ref()
                    .and_then(|check| check.call(normalized))
            }
        }
    };
    let Value::Object(result) = instance else {
        unreachable!()
    };
    (result, error)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn loaded_values_keep_their_types() {
        let schema = json!({"properties":{"count":{"type":"integer"},"site":{"format":"uri"}}});
        let schema = schema.as_object().unwrap();
        assert_eq!(
            validate_json_value(&json!({"count":"1"}), schema, "item").unwrap_err(),
            "Invalid item at $.count: '1' is not of type 'integer'"
        );
        validate_json_value(&json!({"count":1,"site":"bad uri"}), schema, "item").unwrap();
    }
}
