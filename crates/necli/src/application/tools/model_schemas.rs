use crate::core::{
    models::{mode::AgentMode, primitives::JsonMap, tools::ToolDescriptor},
    ports::tools::ToolCatalog,
};
use serde_json::Value;

pub fn _compact_schema(schema: &JsonMap) -> JsonMap {
    let mut compact = JsonMap::new();
    for key in [
        "type",
        "description",
        "enum",
        "const",
        "default",
        "required",
        "additionalProperties",
    ] {
        if let Some(value) = schema.get(key) {
            compact.insert(key.into(), value.clone());
        }
    }
    if let Some(props) = schema.get("properties").and_then(Value::as_object) {
        let properties = props
            .iter()
            .map(|(name, sub)| {
                let value = sub
                    .as_object()
                    .map(|o| Value::Object(_compact_schema(o)))
                    .unwrap_or_else(|| sub.clone());
                (name.clone(), value)
            })
            .collect();
        compact.insert("properties".into(), Value::Object(properties));
    }
    if let Some(items) = schema.get("items").and_then(Value::as_object) {
        compact.insert("items".into(), Value::Object(_compact_schema(items)));
    }
    for keyword in ["anyOf", "oneOf"] {
        if let Some(branches) = schema
            .get(keyword)
            .and_then(Value::as_array)
            .filter(|a| a.iter().all(|v| v.get("type").is_some()))
        {
            compact.insert(
                keyword.into(),
                Value::Array(
                    branches
                        .iter()
                        .map(|v| Value::Object(_compact_schema(v.as_object().unwrap())))
                        .collect(),
                ),
            );
        }
    }
    compact
}
pub fn model_tool_schema(descriptor: &ToolDescriptor) -> JsonMap {
    let schema = descriptor
        .model_input_schema
        .as_ref()
        .unwrap_or(&descriptor.input_schema);
    let parameters = if descriptor.compact_model_schema {
        _compact_schema(schema)
    } else {
        schema.clone()
    };
    // The projected schema already owns all of its nested constraints. Keep
    // it independent of the catalog, but don't serialize and clone it again.
    let function = JsonMap::from_iter([
        ("name".into(), descriptor.name.clone().into()),
        ("description".into(), descriptor.description.clone().into()),
        ("parameters".into(), Value::Object(parameters)),
    ]);
    JsonMap::from_iter([
        ("type".into(), "function".into()),
        ("function".into(), Value::Object(function)),
    ])
}
pub fn model_tool_schemas(descriptors: &[ToolDescriptor]) -> Vec<JsonMap> {
    descriptors.iter().map(model_tool_schema).collect()
}
pub fn get_tool_schemas(catalog: &dyn ToolCatalog, mode: AgentMode) -> Vec<JsonMap> {
    model_tool_schemas(&catalog.descriptors(mode))
}
