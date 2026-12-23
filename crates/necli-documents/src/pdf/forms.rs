use lopdf::{Dictionary, Document, Object, ObjectId};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};

struct Field {
    id: ObjectId,
    kind: String,
    flags: i64,
    widgets: Vec<ObjectId>,
}

fn fields(doc: &Document) -> Result<BTreeMap<String, Field>, String> {
    let mut fields = BTreeMap::new();
    let catalog = doc.catalog().map_err(|e| e.to_string())?;
    if !catalog.has(b"AcroForm") {
        return Ok(fields);
    }
    let form = catalog
        .get_deref(b"AcroForm", doc)
        .and_then(Object::as_dict)
        .map_err(|e| e.to_string())?;
    let roots = form
        .get_deref(b"Fields", doc)
        .and_then(Object::as_array)
        .map_err(|e| e.to_string())?;
    let mut stack: Vec<_> = roots
        .iter()
        .map(|root| (root, String::new(), String::new(), 0))
        .collect();
    let mut seen = HashSet::new();
    while let Some((entry, prefix, mut kind, mut flags)) = stack.pop() {
        let id = entry.as_reference().map_err(|e| e.to_string())?;
        if !seen.insert(id) {
            return Err("Cycle in PDF form fields".into());
        }
        let dict = doc.get_dictionary(id).map_err(|e| e.to_string())?;
        if let Ok(name) = dict.get_deref(b"FT", doc).and_then(Object::as_name) {
            kind = String::from_utf8_lossy(name).into_owned();
        }
        if let Ok(value) = dict.get_deref(b"Ff", doc).and_then(Object::as_i64) {
            flags = value;
        }
        let part = dict
            .get_deref(b"T", doc)
            .and_then(lopdf::decode_text_string)
            .unwrap_or_default();
        let name = if prefix.is_empty() {
            part
        } else {
            format!("{prefix}.{part}")
        };
        let mut widgets = Vec::new();
        let mut parent = false;
        if let Ok(children) = dict.get_deref(b"Kids", doc).and_then(Object::as_array) {
            for child in children {
                let kid = child.as_reference().map_err(|e| e.to_string())?;
                if doc
                    .get_dictionary(kid)
                    .map_err(|e| e.to_string())?
                    .has(b"T")
                {
                    stack.push((child, name.clone(), kind.clone(), flags));
                    parent = true;
                } else {
                    widgets.push(kid);
                }
            }
        }
        if !parent && !name.is_empty() {
            if widgets.is_empty() {
                widgets.push(id);
            }
            fields.insert(
                name,
                Field {
                    id,
                    kind,
                    flags,
                    widgets,
                },
            );
        }
    }
    Ok(fields)
}

pub(super) fn inspect(doc: &Document) -> Result<Value, String> {
    let mut data = Map::new();
    for (name, field) in fields(doc)? {
        let dict = doc.get_dictionary(field.id).map_err(|e| e.to_string())?;
        let value = match dict.get_deref(b"V", doc) {
            Ok(Object::Name(state)) => json!(String::from_utf8_lossy(state)),
            Ok(value) => json!(lopdf::decode_text_string(value).ok()),
            Err(_) => Value::Null,
        };
        let kind = match field.kind.as_str() {
            "Tx" => "text",
            "Btn" if field.flags & 0x18000 == 0 => "checkbox",
            _ => "unsupported",
        };
        data.insert(
            name,
            json!({"type":kind,"readOnly":field.flags & 1 != 0,"value":value}),
        );
    }
    Ok(data.into())
}

fn on_state<'a>(doc: &'a Document, widget: &'a Dictionary) -> Result<&'a [u8], String> {
    let appearances = widget
        .get_deref(b"AP", doc)
        .and_then(Object::as_dict)
        .and_then(|ap| ap.get_deref(b"N", doc))
        .and_then(Object::as_dict)
        .map_err(|e| e.to_string())?;
    appearances
        .iter()
        .find(|(k, _)| k.as_slice() != b"Off")
        .map(|(key, _)| key.as_slice())
        .ok_or_else(|| "Missing checkbox appearance".into())
}

pub fn fill(doc: &mut Document, values: &Map<String, Value>) -> Result<(), String> {
    let fields = fields(doc)?;
    let mut refresh = false;
    for (name, value) in values {
        let field = fields
            .get(name)
            .ok_or_else(|| format!("Unknown form field: {name}"))?;
        if field.flags & 1 != 0 {
            return Err(format!("Read-only field: {name}"));
        }
        let content = match (field.kind.as_str(), value) {
            ("Tx", Value::String(text)) => {
                let dict = doc.get_dictionary(field.id).map_err(|e| e.to_string())?;
                if let Ok(max) = dict.get_deref(b"MaxLen", doc).and_then(Object::as_i64) {
                    if text.chars().count() as i64 > max {
                        return Err(format!("Value too long for {name}"));
                    }
                }
                for &id in &field.widgets {
                    doc.get_dictionary_mut(id)
                        .map_err(|e| e.to_string())?
                        .remove(b"AP");
                }
                refresh = true;
                lopdf::text_string(text)
            }
            ("Btn", Value::Bool(checked)) if field.flags & 0x18000 == 0 => {
                let mut state = Object::Name(b"Off".to_vec());
                for &id in &field.widgets {
                    if *checked {
                        let widget = doc.get_dictionary(id).map_err(|e| e.to_string())?;
                        state = Object::Name(on_state(doc, widget)?.to_vec());
                    }
                    doc.get_dictionary_mut(id)
                        .map_err(|e| e.to_string())?
                        .set("AS", state.clone());
                }
                state
            }
            _ => {
                return Err(format!(
                    "Expected a text field with a string or a checkbox with a boolean: {name}"
                ))
            }
        };
        doc.get_dictionary_mut(field.id)
            .map_err(|e| e.to_string())?
            .set("V", content);
    }
    if refresh {
        let mut form = doc
            .catalog()
            .and_then(|c| c.get_deref(b"AcroForm", doc))
            .and_then(Object::as_dict)
            .map_err(|e| e.to_string())?
            .clone();
        form.set("NeedAppearances", true);
        let id = doc.add_object(form);
        doc.catalog_mut()
            .map_err(|e| e.to_string())?
            .set("AcroForm", id);
    }
    Ok(())
}
