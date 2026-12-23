use crate::core::json_parser::extract_json;
use serde_json::{json, Map, Value};
use std::sync::LazyLock;

pub fn parse_analysis(raw: &str) -> Result<Map<String, Value>, String> {
    extract_json(raw)
        .and_then(|v| v.as_object().cloned())
        .ok_or_else(|| "model response must contain a JSON object".into())
}

fn _strict_str() -> Value {
    json!({"type": "string"})
}
fn _strict_int() -> Value {
    json!({"type": "integer"})
}
fn _strict_obj(properties: Value) -> Value {
    let required: Vec<_> = properties.as_object().unwrap().keys().cloned().collect();
    json!({"type": "object", "properties": properties, "required": required, "additionalProperties": false})
}
fn _strict_arr(items: Value) -> Value {
    json!({"type":"array", "items":items})
}

pub static ANALYSIS_SCHEMA: LazyLock<Value> = LazyLock::new(|| {
    let counted = || {
        _strict_arr(_strict_obj(
            json!({"label":_strict_str(),"count":_strict_int()}),
        ))
    };
    _strict_obj(json!({
        "headline": _strict_str(),
        "glance": _strict_obj(json!({
            "working":_strict_str(), "hindering":_strict_str(), "quick_wins":_strict_str(), "ambitious":_strict_str()
        })),
        "user_profile": _strict_str(),
        "project_areas": _strict_arr(_strict_obj(json!({"name":_strict_str(),"sessions":_strict_str(),"desc":_strict_str()}))),
        "intents": counted(),
        "session_types": counted(),
        "big_wins": _strict_arr(_strict_obj(json!({"title":_strict_str(),"desc":_strict_str()}))),
        "friction": _strict_arr(_strict_obj(json!({"title":_strict_str(),"desc":_strict_str(),"examples":_strict_arr(_strict_str())}))),
        "satisfaction": counted(),
        "features_to_try": _strict_arr(_strict_obj(json!({"title":_strict_str(),"oneliner":_strict_str(),"why":_strict_str(),"example":_strict_str()}))),
        "usage_patterns": _strict_arr(_strict_obj(json!({"title":_strict_str(),"summary":_strict_str(),"detail":_strict_str(),"prompt":_strict_str()}))),
        "horizon": _strict_arr(_strict_obj(json!({"title":_strict_str(),"possible":_strict_str(),"tip":_strict_str(),"prompt":_strict_str()}))),
        "agents_md": _strict_arr(_strict_obj(json!({"text":_strict_str(),"why":_strict_str()}))),
        "fun_ending": _strict_obj(json!({"headline":_strict_str(),"detail":_strict_str()}))
    }))
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strict_objects_require_every_property_in_order() {
        let schema = &*ANALYSIS_SCHEMA;
        assert_eq!(schema["required"].as_array().unwrap().len(), 14);
        assert_eq!(
            schema["properties"]["glance"]["required"],
            json!(["working", "hindering", "quick_wins", "ambitious"])
        );
        assert_eq!(
            schema["properties"]["friction"]["items"]["additionalProperties"],
            false
        );
        assert!(parse_analysis("[]").is_err());
    }
}
