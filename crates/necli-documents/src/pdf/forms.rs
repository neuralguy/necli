use super::{
    create::compose,
    navigation::{annotations, rect},
    pages::{import, place_form, Geometry},
    preview::bounds,
};
use lopdf::{dictionary, Dictionary, Document, Object, ObjectId};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

#[derive(Clone, Default)]
struct Inherited {
    kind: String,
    flags: i64,
    value: Option<Object>,
    max: Option<i64>,
    options: Vec<(String, String)>,
    align: i64,
}
struct Field {
    id: ObjectId,
    props: Inherited,
    widgets: Vec<ObjectId>,
}
impl Inherited {
    fn inherit(&mut self, doc: &Document, d: &Dictionary) {
        if let Ok(k) = d.get_deref(b"FT", doc).and_then(Object::as_name) {
            self.kind = String::from_utf8_lossy(k).into_owned()
        }
        if let Ok(n) = d.get_deref(b"Ff", doc).and_then(Object::as_i64) {
            self.flags = n
        }
        if let Ok(n) = d.get_deref(b"MaxLen", doc).and_then(Object::as_i64) {
            self.max = Some(n)
        }
        if let Ok(n) = d.get_deref(b"Q", doc).and_then(Object::as_i64) {
            self.align = n
        }
        if let Ok(v) = d.get_deref(b"V", doc) {
            self.value = Some(v.clone())
        }
        if let Ok(opt) = d.get_deref(b"Opt", doc).and_then(Object::as_array) {
            self.options = opt
                .iter()
                .filter_map(|o| {
                    if let Ok(a) = o.as_array() {
                        Some((
                            lopdf::decode_text_string(a.first()?).ok()?,
                            lopdf::decode_text_string(a.get(1)?).ok()?,
                        ))
                    } else {
                        let s = lopdf::decode_text_string(o).ok()?;
                        Some((s.clone(), s))
                    }
                })
                .collect();
        }
    }
    fn name(&self) -> &'static str {
        match self.kind.as_str() {
            "Tx" => "text",
            "Btn" if self.flags & 0x10000 != 0 => "button",
            "Btn" if self.flags & 0x8000 != 0 => "radio",
            "Btn" => "checkbox",
            "Ch" if self.flags & 0x20000 != 0 => "combo",
            "Ch" => "list",
            "Sig" => "signature",
            _ => "unsupported",
        }
    }
}
fn form(doc: &Document) -> Result<Option<&Dictionary>, String> {
    let cat = doc.catalog().map_err(|e| e.to_string())?;
    if !cat.has(b"AcroForm") {
        return Ok(None);
    }
    cat.get_deref(b"AcroForm", doc)
        .and_then(Object::as_dict)
        .map(Some)
        .map_err(|e| e.to_string())
}
fn fields(doc: &Document) -> Result<BTreeMap<String, Field>, String> {
    let mut fields = BTreeMap::new();
    let Some(form) = form(doc)? else {
        return Ok(fields);
    };
    if !form.has(b"Fields") {
        return Ok(fields);
    }
    let roots = form
        .get_deref(b"Fields", doc)
        .and_then(Object::as_array)
        .map_err(|e| e.to_string())?;
    let mut stack = roots
        .iter()
        .map(|o| (o, String::new(), Inherited::default()))
        .collect::<Vec<_>>();
    let mut seen = HashSet::new();
    while let Some((entry, prefix, mut props)) = stack.pop() {
        let id = entry.as_reference().map_err(|e| e.to_string())?;
        if !seen.insert(id) {
            return Err("Cycle in PDF form fields".into());
        }
        let d = doc.get_dictionary(id).map_err(|e| e.to_string())?;
        props.inherit(doc, d);
        let part = d
            .get_deref(b"T", doc)
            .and_then(lopdf::decode_text_string)
            .unwrap_or_default();
        let name = if prefix.is_empty() {
            part
        } else if part.is_empty() {
            prefix
        } else {
            format!("{prefix}.{part}")
        };
        let mut widgets = Vec::new();
        let mut parent = false;
        if let Ok(children) = d.get_deref(b"Kids", doc).and_then(Object::as_array) {
            for child in children {
                let kid = child.as_reference().map_err(|e| e.to_string())?;
                if doc
                    .get_dictionary(kid)
                    .map_err(|e| e.to_string())?
                    .has(b"T")
                {
                    stack.push((child, name.clone(), props.clone()));
                    parent = true;
                } else {
                    widgets.push(kid);
                }
            }
        }
        if !parent && !name.is_empty() {
            if widgets.is_empty() {
                widgets.push(id)
            }
            fields.insert(name, Field { id, props, widgets });
        }
    }
    Ok(fields)
}
fn states<'a>(doc: &'a Document, d: &'a Dictionary) -> Vec<&'a [u8]> {
    d.get_deref(b"AP", doc)
        .and_then(Object::as_dict)
        .and_then(|d| d.get_deref(b"N", doc))
        .and_then(Object::as_dict)
        .map(|d| {
            d.iter()
                .filter_map(|(k, _)| (k != b"Off").then_some(k.as_slice()))
                .collect()
        })
        .unwrap_or_default()
}
fn display(o: &Object) -> Value {
    match o {
        Object::Name(n) => json!(String::from_utf8_lossy(n)),
        Object::Array(a) => a.iter().map(display).collect(),
        _ => json!(lopdf::decode_text_string(o).ok()),
    }
}

pub(super) fn inspect(doc: &Document) -> Result<Value, String> {
    let mut data = Map::new();
    let fields = fields(doc)?;
    if fields.is_empty() {
        return Ok(data.into());
    }
    let mut pages = HashMap::new();
    for (i, id) in doc.page_iter().enumerate() {
        for a in annotations(doc, id).unwrap_or_default() {
            if let Ok(k) = a.as_reference() {
                pages.insert(k, (i + 1, id));
            }
        }
    }
    for (name, f) in fields {
        let p = &f.props;
        let mut info =
            json!({"type":p.name(),"readOnly":p.flags&1!=0,"value":p.value.as_ref().map(display)});
        if p.kind == "Tx" && p.flags & 8192 != 0 {
            info["password"] = true.into();
            info["value"] = Value::Null;
        }
        let mut widgets = Vec::new();
        let mut choices = Vec::new();
        for id in f.widgets {
            let d = doc.get_dictionary(id).map_err(|e| e.to_string())?;
            if let (Some(&(number, page)), Some(rect)) = (pages.get(&id), rect(doc, d, b"Rect")) {
                let bbox = Geometry::new(doc, page)?
                    .to_pdf()
                    .inverse()
                    .transform_rect_bbox(rect);
                widgets.push(json!({"page":number,"bbox":bounds(bbox),"appearance":appearance(doc,d).is_some()}));
            }
            if p.name() == "radio" {
                choices.extend(
                    states(doc, d)
                        .into_iter()
                        .map(|s| String::from_utf8_lossy(s).into_owned()),
                );
            }
        }
        if !widgets.is_empty() {
            info["widgets"] = widgets.into();
        }
        if !choices.is_empty() {
            info["options"] = choices.into();
        }
        if !p.options.is_empty() {
            info["options"] = json!(p.options)
        }
        if let Some(max) = p.max {
            info["maxLength"] = max.into()
        }
        if p.kind == "Tx" && p.flags & 4096 != 0 {
            info["multiline"] = true.into()
        }
        data.insert(name, info);
    }
    Ok(data.into())
}
fn appearance(doc: &Document, d: &Dictionary) -> Option<ObjectId> {
    let normal = d
        .get_deref(b"AP", doc)
        .and_then(Object::as_dict)
        .ok()?
        .get(b"N")
        .ok()?;
    let (id, n) = doc.dereference(normal).ok()?;
    if n.as_stream().is_ok() {
        return id;
    }
    let state = d.get(b"AS").and_then(Object::as_name).unwrap_or(b"Off");
    n.as_dict()
        .ok()?
        .get(state)
        .and_then(Object::as_reference)
        .ok()
}
fn normal(doc: &mut Document, id: ObjectId, text: &str, p: &Inherited) -> Result<(), String> {
    let widget = doc.get_dictionary(id).map_err(|e| e.to_string())?;
    let Some(rect) = rect(doc, widget, b"Rect") else {
        return Ok(());
    };
    let (w, h) = (rect.width() as f32, rect.height() as f32);
    if w < 2. || h < 2. {
        return Err("Field rectangle is too small".into());
    }
    let multiline = p.flags & 4096 != 0 || p.name() == "list";
    if !multiline && text.contains(['\n', '\r']) {
        return Err("A single-line field cannot contain a newline".into());
    }
    let align = match p.align {
        1 => "center",
        2 => "right",
        _ => "left",
    };
    let mut item = json!({"type":"text","text":text,"x":1,"y":1,"width":w-2.,"height":h-2.,"align":align,"valign":if multiline{"top"}else{"middle"}});
    let mut size = (h * 0.68).min(12.);
    loop {
        item["size"] = size.into();
        let metrics = super::measure(&item)?;
        if metrics["height"].as_f64().unwrap() <= f64::from(h - 2.)
            && (multiline || metrics["lines"].as_array().unwrap().len() == 1)
        {
            break;
        }
        size *= 0.85;
        if size < 2. {
            return Err("Field value does not fit its rectangle".into());
        }
    }
    let items = [item];
    let layer = compose([(1, w, h, items.as_slice())], 1, &mut Vec::new())?;
    let source = import(doc, layer)?[0];
    let mut ap = lopdf::xobject::form(
        vec![0., 0., w, h],
        vec![1., 0., 0., 1., 0., 0.],
        super::streams::page_data(doc, source)?,
    );
    ap.dict
        .set("Resources", super::streams::resources(doc, source)?);
    let appearance = doc.add_object(ap);
    doc.get_dictionary_mut(id)
        .map_err(|e| e.to_string())?
        .set("AP", dictionary! {"N"=>appearance});
    Ok(())
}

pub fn fill(doc: &mut Document, values: &Map<String, Value>) -> Result<(), String> {
    if form(doc)?.is_some_and(|f| f.has(b"XFA")) {
        return Err("Cannot update XFA forms".into());
    }
    let fields = fields(doc)?;
    for (name, value) in values {
        let f = fields
            .get(name)
            .ok_or_else(|| format!("Unknown form field: {name}"))?;
        let p = &f.props;
        if p.flags & 1 != 0 {
            return Err(format!("Read-only field: {name}"));
        }
        let content = match (p.name(), value) {
            ("text", Value::String(text)) => {
                if p.max.is_some_and(|max| text.chars().count() as i64 > max) {
                    return Err(format!("Value too long for {name}"));
                }
                let display = if p.flags & 8192 != 0 {
                    "•".repeat(text.chars().count())
                } else {
                    text.clone()
                };
                for &id in &f.widgets {
                    normal(doc, id, &display, p)?
                }
                lopdf::text_string(text)
            }
            ("checkbox", Value::Bool(_)) | ("radio", Value::String(_)) => {
                let mut selected = None;
                let mut on = false;
                for &id in &f.widgets {
                    let widget = doc.get_dictionary(id).map_err(|e| e.to_string())?;
                    let options = states(doc, widget);
                    let state = if value == true {
                        Some(
                            *options
                                .first()
                                .ok_or_else(|| format!("Missing checkbox appearance for {name}"))?,
                        )
                    } else if let Some(key) = value.as_str() {
                        options
                            .into_iter()
                            .find(|&s| s == key.as_bytes() && (!on || p.flags & 0x2000000 != 0))
                    } else {
                        None
                    };
                    let state = state.map(|s| s.to_vec());
                    if let Some(s) = &state {
                        selected = Some(s.clone());
                        on = true;
                    }
                    doc.get_dictionary_mut(id)
                        .map_err(|e| e.to_string())?
                        .set("AS", Object::Name(state.unwrap_or_else(|| b"Off".to_vec())));
                }
                if p.name() == "radio" && !on {
                    return Err(format!("Unknown radio option for {name}"));
                }
                Object::Name(selected.unwrap_or_else(|| b"Off".to_vec()))
            }
            ("combo" | "list", _) => {
                let many = value.as_array();
                if many.is_some() && (p.name() != "list" || p.flags & 0x200000 == 0) {
                    return Err(format!("{name} does not accept multiple choices"));
                }
                let mut selected = BTreeMap::new();
                for v in many
                    .map(Vec::as_slice)
                    .unwrap_or(std::slice::from_ref(value))
                {
                    let s = v.as_str().ok_or("Expected a choice string")?;
                    let index = p
                        .options
                        .iter()
                        .position(|o| o.0 == s)
                        .or_else(|| p.options.iter().position(|o| o.1 == s));
                    if let Some(i) = index {
                        let (key, label) = &p.options[i];
                        if selected.insert(i, (key.as_str(), label.as_str())).is_some() {
                            return Err(format!("Duplicate choice {s} for {name}"));
                        }
                    } else if p.name() == "combo" && p.flags & 0x40000 != 0 {
                        selected.insert(0, (s, s));
                    } else {
                        return Err(format!("Unknown choice {s} for {name}"));
                    }
                }
                let labels = selected
                    .values()
                    .map(|(_, label)| *label)
                    .collect::<Vec<_>>()
                    .join("\n");
                for &id in &f.widgets {
                    normal(doc, id, &labels, p)?
                }
                let dict = doc.get_dictionary_mut(f.id).map_err(|e| e.to_string())?;
                dict.remove(b"I");
                let mut choices = selected.values().map(|(key, _)| lopdf::text_string(key));
                if many.is_some() {
                    let indices = selected
                        .keys()
                        .map(|&i| Object::Integer(i as i64))
                        .collect::<Vec<_>>();
                    dict.set("I", indices);
                    Object::Array(choices.collect())
                } else {
                    choices.next().unwrap()
                }
            }
            _ => {
                return Err(format!(
                    "Invalid or unsupported {} field value for {name}",
                    p.name()
                ))
            }
        };
        doc.get_dictionary_mut(f.id)
            .map_err(|e| e.to_string())?
            .set("V", content);
    }
    if let Some(mut f) = form(doc)?.cloned() {
        f.set("NeedAppearances", false);
        let id = doc.add_object(f);
        doc.catalog_mut()
            .map_err(|e| e.to_string())?
            .set("AcroForm", id);
    }
    Ok(())
}

pub fn flatten(doc: &mut Document) -> Result<(), String> {
    let Some(form) = form(doc)? else {
        return Ok(());
    };
    if form.has(b"XFA") {
        return Err("Cannot flatten XFA forms".into());
    }
    for f in fields(doc)?.values() {
        if matches!(f.props.name(), "text" | "combo" | "list") {
            let values = match f.props.value.as_ref() {
                Some(Object::Array(a)) => a.as_slice(),
                Some(o) => std::slice::from_ref(o),
                None => &[],
            };
            let mut text = values
                .iter()
                .map(|o| {
                    let value = lopdf::decode_text_string(o)?;
                    Ok(f.props
                        .options
                        .iter()
                        .find(|(k, _)| k == &value)
                        .map_or(value, |(_, label)| label.clone()))
                })
                .collect::<lopdf::Result<Vec<_>>>()
                .map_err(|e| e.to_string())?
                .join("\n");
            if f.props.kind == "Tx" && f.props.flags & 8192 != 0 {
                text = "•".repeat(text.chars().count())
            }
            for &id in &f.widgets {
                if appearance(doc, doc.get_dictionary(id).map_err(|e| e.to_string())?).is_none() {
                    normal(doc, id, &text, &f.props)?
                }
            }
        }
    }
    for page in doc.page_iter().collect::<Vec<_>>() {
        let Some(list) = annotations(doc, page) else {
            continue;
        };
        let mut keep = Vec::new();
        for a in list {
            let d = doc
                .dereference(&a)
                .and_then(|(_, o)| o.as_dict())
                .map_err(|e| e.to_string())?;
            if d.get(b"Subtype").and_then(Object::as_name).ok() != Some(b"Widget") {
                keep.push(a);
                continue;
            }
            if d.get(b"F").and_then(Object::as_i64).unwrap_or(0) & 34 != 0 {
                continue;
            }
            let dest = rect(doc, d, b"Rect").ok_or("Missing widget rectangle")?;
            let ap = appearance(doc, d).ok_or("Missing normal widget appearance")?;
            let stream = doc
                .get_object(ap)
                .and_then(Object::as_stream)
                .map_err(|e| e.to_string())?;
            let mut bbox =
                rect(doc, &stream.dict, b"BBox").ok_or("Missing widget appearance box")?;
            if let Ok(matrix) = stream.dict.get(b"Matrix").and_then(Object::as_array) {
                let m = matrix
                    .iter()
                    .map(|o| o.as_float().map(f64::from))
                    .collect::<Result<Vec<_>, _>>()
                    .map_err(|e| e.to_string())?;
                bbox = hayro::kurbo::Affine::new(
                    m.try_into().map_err(|_| "Invalid appearance transform")?,
                )
                .transform_rect_bbox(bbox);
            }
            if bbox.area() <= 0. {
                return Err("Empty widget appearance".into());
            }
            let sx = dest.width() / bbox.width();
            let sy = dest.height() / bbox.height();
            place_form(
                doc,
                page,
                ap,
                [
                    sx,
                    0.,
                    0.,
                    sy,
                    dest.x0 - sx * bbox.x0,
                    dest.y0 - sy * bbox.y0,
                ]
                .map(|n| n as f32),
            )?;
        }
        doc.get_dictionary_mut(page)
            .map_err(|e| e.to_string())?
            .set("Annots", keep);
    }
    doc.catalog_mut()
        .map_err(|e| e.to_string())?
        .remove(b"AcroForm");
    Ok(())
}
