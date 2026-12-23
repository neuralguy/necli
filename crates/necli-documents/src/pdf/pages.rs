use super::{
    create::{compose, Item},
    select,
};
use lopdf::{dictionary, Dictionary, Document, Object, ObjectId, Stream};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::HashSet;

fn inherited<'a>(
    doc: &'a Document,
    mut id: ObjectId,
    key: &[u8],
) -> Result<Option<&'a Object>, String> {
    let mut seen = HashSet::new();
    while seen.insert(id) {
        let dict = doc.get_dictionary(id).map_err(|e| e.to_string())?;
        if let Ok(value) = dict.get(key) {
            return Ok(Some(value));
        }
        if !dict.has(b"Parent") {
            return Ok(None);
        }
        id = dict
            .get(b"Parent")
            .and_then(Object::as_reference)
            .map_err(|e| e.to_string())?;
    }
    Err("Cycle in PDF page parents".into())
}

fn page_box(doc: &Document, id: ObjectId, key: &[u8]) -> Result<Option<[f32; 4]>, String> {
    let Some(value) = inherited(doc, id, key)? else {
        return Ok(None);
    };
    let coords = doc
        .dereference(value)
        .and_then(|(_, o)| o.as_array())
        .map_err(|e| e.to_string())?;
    let mut rect = [0.0; 4];
    if coords.len() != 4 {
        return Err("Invalid page box".into());
    }
    for (out, n) in rect.iter_mut().zip(coords) {
        *out = doc
            .dereference(n)
            .and_then(|(_, n)| n.as_float())
            .map_err(|e| e.to_string())?;
    }
    if !rect.iter().all(|n| n.is_finite()) || rect[0] >= rect[2] || rect[1] >= rect[3] {
        return Err("Invalid page bounds".into());
    }
    Ok(Some(rect))
}

fn rotation(doc: &Document, id: ObjectId) -> Result<i64, String> {
    let Some(value) = inherited(doc, id, b"Rotate")? else {
        return Ok(0);
    };
    let degrees = doc
        .dereference(value)
        .and_then(|(_, o)| o.as_i64())
        .map_err(|e| e.to_string())?;
    if degrees % 90 != 0 {
        return Err("Page rotation must be a multiple of 90".into());
    }
    Ok(degrees.rem_euclid(360))
}

struct Geometry {
    bounds: [f32; 4],
    width: f32,
    height: f32,
    angle: i64,
}

impl Geometry {
    fn new(doc: &Document, id: ObjectId) -> Result<Self, String> {
        let mut bounds = page_box(doc, id, b"MediaBox")?.ok_or("Missing MediaBox")?;
        if let Some(crop) = page_box(doc, id, b"CropBox")? {
            for i in 0..2 {
                bounds[i] = bounds[i].max(crop[i]);
                bounds[i + 2] = bounds[i + 2].min(crop[i + 2]);
            }
        }
        let mut width = bounds[2] - bounds[0];
        let mut height = bounds[3] - bounds[1];
        if width <= 0.0 || height <= 0.0 {
            return Err("CropBox outside MediaBox".into());
        }
        let angle = rotation(doc, id)?;
        if angle % 180 != 0 {
            std::mem::swap(&mut width, &mut height);
        }
        Ok(Self {
            bounds,
            width,
            height,
            angle,
        })
    }

    fn transform(&self) -> [f32; 6] {
        let [left, bottom, right, top] = self.bounds;
        match self.angle {
            90 => [0., 1., -1., 0., right, bottom],
            180 => [-1., 0., 0., -1., right, top],
            270 => [0., -1., 1., 0., left, top],
            _ => [1., 0., 0., 1., left, bottom],
        }
    }
}

pub fn inspect(path: &std::path::Path, pages: Option<&[u32]>, text: bool) -> Result<Value, String> {
    let reader = super::render::Reader::open(path)?;
    let doc = &reader.doc;
    let mut details = Vec::new();
    reader.visit(pages, text, |number, id, images, page| {
        let geom = Geometry::new(doc, id)?;
        let fonts = doc.get_page_fonts(id).map_err(|e| e.to_string())?;
        let names = fonts
            .values()
            .filter_map(|font| font.get(b"BaseFont").and_then(Object::as_name).ok())
            .map(String::from_utf8_lossy)
            .collect::<Vec<_>>();
        let mut detail = json!({"page":number,"width":geom.width,"height":geom.height,"rotation":geom.angle,"fonts":names,"images":images});
        if text {
            detail["text"] = page.text.into();
            detail["tables"] = json!(page.tables);
        }
        details.push(detail);
        Ok(())
    })?;
    Ok(
        json!({"format":"pdf","version":doc.version,"pageCount":reader.ids.len(),"metadata":super::metadata(doc),"fields":super::forms::inspect(doc)?,"pages":details}),
    )
}

fn validate_page(doc: &Document, id: ObjectId) -> Result<(), String> {
    Geometry::new(doc, id)?;
    if let Some(resources) = inherited(doc, id, b"Resources")? {
        doc.dereference(resources)
            .and_then(|(_, o)| o.as_dict())
            .map_err(|e| e.to_string())?;
    }
    let page = doc.get_dictionary(id).map_err(|e| e.to_string())?;
    if page.has(b"Contents") {
        let object = page
            .get_deref(b"Contents", doc)
            .map_err(|e| e.to_string())?;
        let streams = match object {
            Object::Array(array) => array.as_slice(),
            _ => std::slice::from_ref(object),
        };
        for stream in streams {
            doc.dereference(stream)
                .and_then(|(_, o)| o.as_stream())
                .and_then(Stream::get_plain_content)
                .map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

pub fn validate(doc: &mut Document) -> Value {
    let mut errors = Vec::new();
    let ids: Vec<_> = doc.page_iter().collect();
    let count = doc
        .catalog()
        .and_then(|cat| cat.get_deref(b"Pages", doc))
        .and_then(Object::as_dict)
        .and_then(|tree| tree.get_deref(b"Count", doc))
        .and_then(Object::as_i64);
    if ids.is_empty() || count.ok() != Some(ids.len() as i64) {
        errors.push("Invalid page tree or page count".to_owned());
    }
    for id in doc.traverse_objects(|_| {}) {
        if !doc.has_object(id) {
            errors.push(format!("Missing object {} {}", id.0, id.1));
        }
    }
    let mut seen = HashSet::new();
    for (i, &id) in ids.iter().enumerate() {
        if !seen.insert(id) {
            errors.push(format!("Duplicate page object at page {}", i + 1));
        }
        if let Err(e) = validate_page(doc, id) {
            errors.push(format!("Page {}: {e}", i + 1));
        }
    }
    json!({"ok":errors.is_empty(),"pageCount":ids.len(),"errors":errors})
}

fn flatten(doc: &mut Document, ids: &[ObjectId]) -> Result<(), String> {
    for &id in ids {
        for key in ["Resources", "MediaBox", "CropBox", "Rotate"] {
            if doc
                .get_dictionary(id)
                .map_err(|e| e.to_string())?
                .has(key.as_bytes())
            {
                continue;
            }
            if let Some(value) = inherited(doc, id, key.as_bytes())?.cloned() {
                doc.get_dictionary_mut(id)
                    .map_err(|e| e.to_string())?
                    .set(key, value);
            }
        }
    }
    Ok(())
}

fn set_tree(doc: &mut Document, ids: &[ObjectId]) -> Result<(), String> {
    if ids.is_empty() {
        return Err("A PDF needs at least one page".into());
    }
    let kids: Vec<_> = ids.iter().copied().map(Object::Reference).collect();
    let root =
        doc.add_object(dictionary! {"Type"=>"Pages", "Kids"=>kids, "Count"=>ids.len() as i64});
    for &id in ids {
        doc.get_dictionary_mut(id)
            .map_err(|e| e.to_string())?
            .set("Parent", root);
    }
    let catalog = doc.catalog_mut().map_err(|e| e.to_string())?;
    catalog.set("Pages", root);
    catalog.remove(b"PageLabels");
    Ok(())
}

pub fn retain(doc: &mut Document, numbers: &[u32]) -> Result<(), String> {
    let ids: Vec<_> = doc.page_iter().collect();
    let keep = select(&ids, numbers)?;
    if keep.len() != ids.len() && doc.catalog().map_err(|e| e.to_string())?.has(b"AcroForm") {
        return Err("Cannot remove pages from a PDF with an interactive form".into());
    }
    flatten(doc, &keep)?;
    set_tree(doc, &keep)?;
    if keep.len() != ids.len() {
        let selected: HashSet<_> = keep.into_iter().collect();
        let catalog = doc.catalog_mut().map_err(|e| e.to_string())?;
        for key in ["Outlines", "OpenAction", "StructTreeRoot", "Names", "Dests"] {
            catalog.remove(key.as_bytes());
        }
        for id in ids.into_iter().filter(|id| !selected.contains(id)) {
            doc.delete_object(id);
        }
    }
    Ok(())
}

fn import(doc: &mut Document, mut other: Document) -> Result<Vec<ObjectId>, String> {
    other.prune_objects();
    other.renumber_objects_with(doc.max_id.checked_add(1).ok_or("Object number overflow")?);
    let ids: Vec<_> = other.page_iter().collect();
    flatten(&mut other, &ids)?;
    doc.max_id = other.max_id;
    doc.version = doc.version.clone().max(other.version);
    doc.objects.extend(other.objects);
    Ok(ids)
}

pub fn append(doc: &mut Document, other: Document) -> Result<(), String> {
    if other.catalog().map_err(|e| e.to_string())?.has(b"AcroForm") {
        return Err("Cannot append a PDF with an interactive form".into());
    }
    let mut ids: Vec<_> = doc.page_iter().collect();
    flatten(doc, &ids)?;
    ids.extend(import(doc, other)?);
    set_tree(doc, &ids)
}

fn overlay(
    doc: &mut Document,
    target: ObjectId,
    source: ObjectId,
    geometry: &Geometry,
) -> Result<(), String> {
    let contents = doc.get_page_content(source).map_err(|e| e.to_string())?;
    let form_resources = inherited(doc, source, b"Resources")?
        .cloned()
        .unwrap_or_else(|| dictionary! {}.into());
    let mut form = lopdf::xobject::form(
        vec![0., 0., geometry.width, geometry.height],
        geometry.transform().to_vec(),
        contents,
    );
    form.dict.set("Resources", form_resources);
    let form_id = doc.add_object(form);
    let mut resources = match inherited(doc, target, b"Resources")? {
        None => Dictionary::new(),
        Some(value) => doc
            .dereference(value)
            .and_then(|(_, o)| o.as_dict())
            .map_err(|e| e.to_string())?
            .clone(),
    };
    let mut xobjects = if resources.has(b"XObject") {
        resources
            .get_deref(b"XObject", doc)
            .and_then(Object::as_dict)
            .map_err(|e| e.to_string())?
            .clone()
    } else {
        Dictionary::new()
    };
    let mut name = format!("Overlay{}", form_id.0);
    while xobjects.has(name.as_bytes()) {
        name.push('_');
    }
    xobjects.set(name.as_bytes(), form_id);
    resources.set("XObject", xobjects);
    let mut streams = vec![Object::Reference(
        doc.add_object(Stream::new(dictionary! {}, b"q\n".to_vec())),
    )];
    streams.extend(
        doc.get_page_contents(target)
            .into_iter()
            .map(Object::Reference),
    );
    let paint = format!("\nQ\nq /{name} Do Q\n");
    streams.push(
        doc.add_object(Stream::new(dictionary! {}, paint.into_bytes()))
            .into(),
    );
    let page = doc.get_dictionary_mut(target).map_err(|e| e.to_string())?;
    page.set("Contents", streams);
    page.set("Resources", resources);
    Ok(())
}

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Edit {
    Rotate {
        pages: Option<Vec<u32>>,
        degrees: i64,
    },
    Overlay {
        pages: Option<Vec<u32>>,
        items: Vec<Item>,
    },
}

pub fn edit(doc: &mut Document, operations: &[Edit]) -> Result<(), String> {
    let ids: Vec<_> = doc.page_iter().collect();
    let all: Vec<_> = (1..=ids.len() as u32).collect();
    for op in operations {
        let numbers = match op {
            Edit::Rotate { pages, .. } | Edit::Overlay { pages, .. } => {
                pages.as_deref().unwrap_or(&all)
            }
        };
        let targets = select(&ids, numbers)?;
        match op {
            Edit::Rotate { degrees, .. } => {
                for id in targets {
                    let angle = (rotation(doc, id)? + degrees).rem_euclid(360);
                    doc.get_dictionary_mut(id)
                        .map_err(|e| e.to_string())?
                        .set("Rotate", angle);
                }
            }
            Edit::Overlay { items, .. } => {
                let sizes = targets
                    .iter()
                    .map(|&id| Geometry::new(doc, id))
                    .collect::<Result<Vec<_>, _>>()?;
                let specs = numbers
                    .iter()
                    .zip(&sizes)
                    .map(|(&number, g)| (number as usize, g.width, g.height, items.as_slice()));
                let layer = compose(specs, ids.len())?;
                let sources = import(doc, layer)?;
                for ((target, source), geometry) in targets.into_iter().zip(sources).zip(&sizes) {
                    overlay(doc, target, source, geometry)?;
                }
            }
        }
    }
    Ok(())
}

pub fn save(mut doc: Document, metadata: Option<&Value>) -> Result<Vec<u8>, String> {
    if let Some(values) = metadata.and_then(Value::as_object) {
        let mut info = doc
            .trailer
            .get_deref(b"Info", &doc)
            .and_then(Object::as_dict)
            .cloned()
            .unwrap_or_default();
        for (key, value) in values {
            let mut name = key.clone();
            name[..1].make_ascii_uppercase();
            info.set(name, lopdf::text_string(value.as_str().unwrap_or_default()));
        }
        let id = doc.add_object(info);
        doc.trailer.set("Info", id);
    }
    doc.trailer.remove(b"Prev");
    doc.trailer.remove(b"XRefStm");
    doc.prune_objects();
    let mut data = Vec::new();
    doc.save_to(&mut data).map_err(|e| e.to_string())?;
    Ok(data)
}
