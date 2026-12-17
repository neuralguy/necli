use crate::core::{model_mapper::truthy, models::primitives::JsonMap};
use serde_json::{json, Value};

/// Walk all dictionaries in postorder. Child object transformations must be
/// completed before the containing property can become nullable.
fn _walk_schema_nodes(node: &mut Value, visitor: &mut impl FnMut(&mut JsonMap)) {
    match node {
        Value::Object(obj) => {
            for item in obj.values_mut() {
                _walk_schema_nodes(item, visitor);
            }
            visitor(obj);
        }
        Value::Array(arr) => {
            for item in arr {
                _walk_schema_nodes(item, visitor);
            }
        }
        _ => {}
    }
}

pub fn _is_strict_compatible(params: &Value) -> bool {
    match params {
        Value::Object(map) => {
            if params["type"] == "object"
                && params["properties"]
                    .as_object()
                    .is_none_or(JsonMap::is_empty)
            {
                return false;
            }
            map.values().all(_is_strict_compatible)
        }
        Value::Array(items) => items.iter().all(_is_strict_compatible),
        _ => true,
    }
}
fn branches(node: &JsonMap) -> Option<&Vec<Value>> {
    node.get("anyOf")
        .filter(|v| truthy(v))
        .or_else(|| node.get("oneOf"))
        .and_then(Value::as_array)
}
pub fn _make_nullable(prop: &mut JsonMap) {
    match prop.get_mut("type") {
        Some(v @ Value::String(_)) => *v = json!([v, "null"]),
        Some(Value::Array(types)) if !types.iter().any(|t| t == "null") => {
            types.push("null".into())
        }
        _ => {}
    }
    if let Some(Value::Array(choices)) = prop.get_mut("enum") {
        if !choices.contains(&Value::Null) {
            choices.push(Value::Null);
        }
    }
    if let Some(mut items) = branches(prop).cloned() {
        prop.shift_remove("oneOf");
        items.push(json!({"type":"null"}));
        prop.insert("anyOf".into(), Value::Array(items));
    }
}
pub fn _to_strict_params(params: &Value) -> Value {
    let mut schema = params.clone();
    make_strict_params(&mut schema);
    schema
}

fn make_strict_params(schema: &mut Value) {
    _walk_schema_nodes(schema, &mut |node| {
        if node.is_empty() {
            node.insert("type".into(), "string".into());
        }
        let object_constraints = branches(node).is_some_and(|branches| {
            branches.iter().all(|branch| {
                branch.is_object()
                    && branch.get("type").is_none()
                    && (branch.get("required").is_some() || branch.get("properties").is_some())
            })
        });
        if object_constraints {
            node.shift_remove("anyOf");
            node.shift_remove("oneOf");
        } else if let Some(one) = node.shift_remove("oneOf") {
            node.insert("anyOf".into(), one);
        }
        for key in ["allOf", "uniqueItems", "default"] {
            node.shift_remove(key);
        }
        let is_object = node.get("type").is_some_and(|v| {
            v == "object"
                || v.as_array()
                    .is_some_and(|a| a.iter().any(|t| t == "object"))
        });
        if is_object {
            let required = node
                .get("required")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            if let Some(properties) = node
                .get_mut("properties")
                .and_then(Value::as_object_mut)
                .filter(|m| !m.is_empty())
            {
                let mut names: Vec<_> = properties.keys().cloned().collect();
                for (key, prop) in properties {
                    if !required
                        .iter()
                        .any(|item| item.as_str() == Some(key.as_str()))
                    {
                        if let Some(object) = prop.as_object_mut() {
                            _make_nullable(object);
                        }
                    }
                }
                names.sort();
                node.insert(
                    "required".into(),
                    Value::Array(names.into_iter().map(Value::String).collect()),
                );
                node.insert("additionalProperties".into(), false.into());
            }
        }
    });
}
pub fn _remove_claude_constraints(schema: &mut JsonMap) {
    for key in [
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "maxItems",
        "uniqueItems",
    ] {
        schema.shift_remove(key);
    }
    if schema
        .get("minItems")
        .is_some_and(|v| !matches!(v.as_f64(), Some(0.0 | 1.0)))
    {
        schema.shift_remove("minItems");
    }
    for key in [
        "properties",
        "patternProperties",
        "$defs",
        "definitions",
        "dependentSchemas",
    ] {
        if let Some(children) = schema.get_mut(key).and_then(Value::as_object_mut) {
            for child in children.values_mut().filter_map(Value::as_object_mut) {
                _remove_claude_constraints(child);
            }
        }
    }
    for key in [
        "items",
        "additionalProperties",
        "contains",
        "not",
        "if",
        "then",
        "else",
        "propertyNames",
        "unevaluatedProperties",
        "unevaluatedItems",
    ] {
        if let Some(child) = schema.get_mut(key).and_then(Value::as_object_mut) {
            _remove_claude_constraints(child);
        }
    }
    for key in ["allOf", "anyOf", "oneOf", "prefixItems"] {
        if let Some(children) = schema.get_mut(key).and_then(Value::as_array_mut) {
            for child in children.iter_mut().filter_map(Value::as_object_mut) {
                _remove_claude_constraints(child);
            }
        }
    }
}
pub fn _tools_for_model(tools: &[JsonMap], model: &str) -> Vec<JsonMap> {
    project_tools(tools.to_vec(), model)
}

/// One private copy per projection preserves the registration, local
/// validation and fallback routes even if they target another model family.
pub(super) fn project_tools(mut tools: Vec<JsonMap>, model: &str) -> Vec<JsonMap> {
    if tools.is_empty() {
        return tools;
    }
    let normalized = model
        .to_lowercase()
        .replace(['-', '_', '/', '.', ':', '@'], " ");
    let parts: Vec<_> = normalized.split_whitespace().collect();
    if !parts.contains(&"claude")
        || !["opus", "sonnet", "haiku", "fable", "mythos"]
            .iter()
            .any(|p| parts.contains(p))
    {
        for tool in &mut tools {
            make_strict_tool(tool);
        }
        return tools;
    }
    for tool in &mut tools {
        if let Some(function @ Value::Object(_)) = tool.get_mut("function") {
            function["strict"] = false.into();
            if let Some(schema) = function["parameters"].as_object_mut() {
                for key in ["oneOf", "allOf", "anyOf"] {
                    schema.shift_remove(key);
                }
                _remove_claude_constraints(schema);
            }
        }
    }
    tools
}
pub fn _to_strict_tool(tool: &JsonMap) -> JsonMap {
    let mut result = tool.clone();
    make_strict_tool(&mut result);
    result
}

fn make_strict_tool(tool: &mut JsonMap) {
    let Some(function @ Value::Object(_)) = tool.get_mut("function") else {
        return;
    };
    let name = function["name"].as_str().unwrap_or_default();
    if name == "finish" || name.starts_with("mcp__") {
        function["strict"] = false.into();
    } else if _is_strict_compatible(&function["parameters"]) {
        make_strict_params(&mut function["parameters"]);
        function["strict"] = true.into();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn projection_keeps_registered_schema_and_ignores_non_object_functions() {
        let valid = json!({"function":{"name":"check","parameters":{
            "type":"object","properties":{"a":{"type":"number","minimum":2}}
        }}});
        let invalid = json!({"function":"not an object"});
        let tools = vec![
            valid.as_object().unwrap().clone(),
            invalid.as_object().unwrap().clone(),
        ];
        let strict = _tools_for_model(&tools, "gpt");
        let claude = _tools_for_model(&tools, "claude-sonnet");
        assert_eq!(
            strict[0]["function"]["parameters"]["properties"]["a"]["type"],
            json!(["number", "null"])
        );
        assert_eq!(
            claude[0]["function"]["parameters"]["properties"]["a"],
            json!({"type":"number"})
        );
        assert_eq!(tools[0], *valid.as_object().unwrap());
        assert_eq!(strict[1], tools[1]);
        assert_eq!(claude[1], tools[1]);
    }
}
