use super::models::ParaFormat;
use crate::core::models::primitives::JsonMap;
use serde_json::Value;
pub const PARAGRAPH_FORMAT_KEYS: [(&str, &str); 19] = [
    ("align", "align"),
    ("line_spacing", "lineSpacing"),
    ("line_rule", "lineRule"),
    ("line_raw_twips", "lineRawTwips"),
    ("indent_left", "indentLeft"),
    ("indent_right", "indentRight"),
    ("indent_first_line", "indentFirstLine"),
    ("space_before", "spaceBefore"),
    ("space_after", "spaceAfter"),
    ("page_break_before", "pageBreakBefore"),
    ("keep_next", "keepNext"),
    ("keep_lines", "keepLines"),
    ("widow_control", "widowControl"),
    ("contextual_spacing", "contextualSpacing"),
    ("shading_fill", "shadingFill"),
    ("borders", "borders"),
    ("tab_stops", "tabStops"),
    ("drop_cap", "dropCap"),
    ("bidi", "bidi"),
];
pub fn paragraph_format_from_json(values: &JsonMap) -> Result<ParaFormat, String> {
    let mut out = JsonMap::new();
    for (k, v) in values.iter().filter(|(_, v)| !v.is_null()) {
        if let Some((attr, _)) = PARAGRAPH_FORMAT_KEYS
            .iter()
            .find(|(a, b)| k == *a || k == *b)
        {
            out.insert(attr.to_string(), v.clone());
        }
    }
    serde_json::from_value(Value::Object(out)).map_err(|e| e.to_string())
}
pub fn paragraph_format_to_json(formatting: Option<&ParaFormat>) -> Option<JsonMap> {
    let raw = serde_json::to_value(formatting?).ok()?;
    Some(
        PARAGRAPH_FORMAT_KEYS
            .into_iter()
            .filter(|(k, _)| !raw[*k].is_null())
            .map(|(k, v)| (v.to_owned(), raw[k].clone()))
            .collect(),
    )
}
