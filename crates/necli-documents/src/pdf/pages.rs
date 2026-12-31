use super::{create::compose, navigation::Navigation, select, streams, xmp};
use lopdf::{dictionary, Dictionary, Document, Object, ObjectId, Stream};
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) fn inherited<'a>(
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
    for i in 0..2 {
        if rect[i] > rect[i + 2] {
            rect.swap(i, i + 2);
        }
    }
    if !rect.iter().all(|n| n.is_finite()) || rect[0] == rect[2] || rect[1] == rect[3] {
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

#[derive(Clone, Copy)]
pub(super) struct Geometry {
    bounds: [f32; 4],
    pub width: f32,
    pub height: f32,
    pub angle: i64,
    pub unit: f32,
}

impl Geometry {
    pub fn new(doc: &Document, id: ObjectId) -> Result<Self, String> {
        let mut bounds = page_box(doc, id, b"MediaBox")?.ok_or("Missing MediaBox")?;
        if let Some(crop) = page_box(doc, id, b"CropBox")? {
            for i in 0..2 {
                bounds[i] = bounds[i].max(crop[i]);
                bounds[i + 2] = bounds[i + 2].min(crop[i + 2]);
            }
        }
        let page = doc.get_dictionary(id).map_err(|e| e.to_string())?;
        let unit = if page.has(b"UserUnit") {
            page.get_deref(b"UserUnit", doc)
                .and_then(Object::as_float)
                .map_err(|e| e.to_string())?
        } else {
            1.
        };
        if !(unit > 0. && unit <= 75000.) {
            return Err("Invalid UserUnit".into());
        }
        let mut width = (bounds[2] - bounds[0]) * unit;
        let mut height = (bounds[3] - bounds[1]) * unit;
        if !width.is_finite() || !height.is_finite() || width <= 0.0 || height <= 0.0 {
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
            unit,
        })
    }

    fn transform(&self) -> [f32; 6] {
        let [left, bottom, right, top] = self.bounds;
        let u = self.unit.recip();
        match self.angle {
            90 => [0., u, -u, 0., right, bottom],
            180 => [-u, 0., 0., -u, right, top],
            270 => [0., -u, u, 0., left, top],
            _ => [u, 0., 0., u, left, bottom],
        }
    }

    pub fn to_pdf(self) -> hayro::kurbo::Affine {
        use hayro::kurbo::Affine;
        Affine::new(self.transform().map(f64::from))
            * Affine::new([1., 0., 0., -1., 0., self.height.into()])
    }

    pub fn viewport(self) -> hayro::kurbo::Rect {
        hayro::kurbo::Rect::new(0., 0., self.width.into(), self.height.into())
    }
}

fn font_names(doc: &Document, id: ObjectId) -> Result<Vec<String>, String> {
    let mut names = std::collections::BTreeSet::new();
    let mut stack = Vec::new();
    if let Some(resources) = inherited(doc, id, b"Resources")? {
        stack.push(resources)
    }
    let mut seen = HashSet::new();
    while let Some(obj) = stack.pop() {
        let resources = doc
            .dereference(obj)
            .and_then(|(_, o)| o.as_dict())
            .map_err(|e| e.to_string())?;
        if let Ok(fonts) = resources.get_deref(b"Font", doc).and_then(Object::as_dict) {
            for (_, font) in fonts.iter() {
                if let Ok(name) = doc
                    .dereference(font)
                    .and_then(|(_, o)| o.as_dict())
                    .and_then(|d| d.get_deref(b"BaseFont", doc))
                    .and_then(Object::as_name)
                {
                    names.insert(String::from_utf8_lossy(name).into_owned());
                }
            }
        }
        if let Ok(forms) = resources
            .get_deref(b"XObject", doc)
            .and_then(Object::as_dict)
        {
            for (_, form) in forms.iter() {
                if let Ok((Some(id), Object::Stream(s))) = doc.dereference(form) {
                    if seen.insert(id) {
                        if let Ok(res) = s.dict.get(b"Resources") {
                            stack.push(res);
                        }
                    }
                }
            }
        }
    }
    Ok(names.into_iter().collect())
}

pub fn inspect(
    path: &std::path::Path,
    pages: Option<&[u32]>,
    opts: &super::render::Options<'_>,
) -> Result<Value, String> {
    let reader = super::render::Reader::open(path)?;
    let doc = &reader.doc;
    let mut details = Vec::new();
    let mut last: Option<(u32, Vec<String>)> = None;
    let mut budget = 0;
    reader.visit(pages, opts, |number, id, images, mut page| {
        if opts.strict {
            let mut errors = Vec::new();
            let mut warnings = Vec::new();
            streams::check(doc, id, number as usize, &mut errors, &mut warnings);
            errors.extend(warnings);
            if !errors.is_empty() {
                return Err(errors.join(", "));
            }
        }
        let mut detail = json!({"page":number});
        if let Ok(g) = Geometry::new(doc, id) {
            detail["width"] = g.width.into();
            detail["height"] = g.height.into();
            if !opts.matches_only {
                detail["rotation"] = g.angle.into();
            }
            if opts.details {
                detail["userUnit"] = g.unit.into();
            }
        }
        if !opts.matches_only {
            detail["images"] = images.into();
            detail["likelyScan"] = page.scan.into();
            match font_names(doc, id) {
                Ok(names) => detail["fonts"] = json!(names),
                Err(e) if opts.strict => return Err(e),
                Err(e) => page.warnings.push(e),
            }
        }
        if opts.query.is_some() {
            detail["matches"] = page.hits.into()
        }
        if opts.text && !opts.matches_only {
            detail["text"] = page.text.into();
            if opts.details {
                if let (Some((previous, header)), Some(first)) = (&last, page.tables.first()) {
                    if *previous + 1 == number
                        && first.first() == Some(header)
                        && page.table_info[0]["header"] == true
                    {
                        page.table_info[0]["continuedFrom"] = (*previous).into();
                    }
                }
                last = page
                    .tables
                    .last()
                    .and_then(|t| t.first())
                    .map(|r| (number, r.clone()));
                detail["blocks"] = page.blocks.into();
                detail["tableLayout"] = page.table_info.into();
            }
            detail["tables"] = json!(page.tables);
            if opts.hidden {
                detail["hiddenText"] = page.hidden.into()
            }
            if opts.ocr.is_some() {
                detail["ocr"] = page.ocr.into()
            }
        }
        if !page.warnings.is_empty() {
            detail["warnings"] = page.warnings.into()
        }
        budget += serde_json::to_vec(&detail)
            .map_err(|e| e.to_string())?
            .len();
        if budget > 64 * 1024 * 1024 {
            return Err("PDF extraction exceeds 64 MiB, select fewer pages".into());
        }
        details.push(detail);
        Ok(true)
    })?;
    if opts.matches_only {
        let mut result = json!({"pageCount":reader.ids.len()});
        result["pages"] = details.into();
        return Ok(result);
    }
    let mut issues = Vec::new();
    let mut result = match Navigation::current(doc, &reader.ids) {
        Ok(nav) => nav.describe(doc, &reader.ids, &mut details, &mut issues),
        Err(e) => {
            issues.push(e);
            json!({})
        }
    };
    let fields = super::forms::inspect(doc).unwrap_or_else(|e| {
        issues.push(e);
        json!({})
    });
    let cat = doc.catalog().map_err(|e| e.to_string())?;
    result["format"] = "pdf".into();
    result["version"] = doc.version.clone().into();
    result["pageCount"] = reader.ids.len().into();
    result["metadata"] = super::metadata(doc);
    result["fields"] = fields;
    result["pages"] = details.into();
    result["tagged"] = cat.has(b"StructTreeRoot").into();
    result["signed"] = signed(doc).into();
    if opts.details {
        match xmp::read(doc) {
            Ok(data) => result["xmp"] = data,
            Err(e) => issues.push(e),
        }
    }
    if !issues.is_empty() {
        if opts.strict {
            return Err(issues.join(", "));
        }
        result["warnings"] = issues.into();
    }
    Ok(result)
}

fn signed(doc: &Document) -> bool {
    doc.objects.values().any(|o| {
        o.as_dict()
            .is_ok_and(|d| d.has(b"ByteRange") && d.has(b"Contents"))
    })
}

pub fn writable(doc: &Document) -> Result<(), String> {
    if signed(doc) {
        return Err("Rewriting a signed PDF would invalidate its signatures".into());
    }
    Ok(())
}

pub fn preflight(path: &std::path::Path) -> Result<Value, String> {
    let bytes = super::bytes(path)?;
    let mut doc = super::parse(path, &bytes)?;
    let mut report = validate(&mut doc);
    let reader = match super::render::Reader::new(doc, bytes) {
        Ok(reader) => reader,
        Err(e) => {
            report["errors"].as_array_mut().unwrap().push(e.into());
            report["ok"] = false.into();
            return Ok(report);
        }
    };
    let mut issues = Vec::new();
    reader.visit(
        None,
        &super::render::Options {
            text: true,
            ..Default::default()
        },
        |number, _, _, page| {
            issues.extend(
                page.warnings
                    .into_iter()
                    .map(|w| format!("Page {number}: {w}"))
                    .filter(|w| !report["errors"].as_array().unwrap().iter().any(|e| e == w)),
            );
            Ok(true)
        },
    )?;
    if !issues.is_empty() {
        if let Some(existing) = report["warnings"].as_array_mut() {
            existing.extend(issues.into_iter().map(Value::from))
        } else {
            report["warnings"] = issues.into()
        }
    }
    Ok(report)
}

pub fn validate(doc: &mut Document) -> Value {
    let mut errors = Vec::new();
    let mut warnings = Vec::new();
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
        streams::check(doc, id, i + 1, &mut errors, &mut warnings);
    }
    match Navigation::current(doc, &ids) {
        Ok(nav) => {
            let mut pages = (1..=ids.len())
                .map(|page| json!({"page":page}))
                .collect::<Vec<_>>();
            nav.describe(doc, &ids, &mut pages, &mut errors);
        }
        Err(e) => errors.push(e),
    }
    if let Err(e) = xmp::read(doc) {
        warnings.push(e)
    }
    match super::forms::inspect(doc) {
        Err(e) => errors.push(e),
        Ok(fields) => {
            for (name, field) in fields.as_object().unwrap() {
                if let Some(widgets) = field["widgets"].as_array() {
                    for w in widgets.iter().filter(|w| w["appearance"] == false) {
                        warnings.push(format!(
                            "Page {}: field {name} has no normal appearance",
                            w["page"]
                        ));
                    }
                }
            }
        }
    }
    if signed(doc) {
        warnings.push("Signed document. Signatures have not been verified".into())
    }
    let mut result = json!({"ok":errors.is_empty(),"pageCount":ids.len(),"errors":errors});
    if !warnings.is_empty() {
        result["warnings"] = warnings.into()
    }
    result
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
    Ok(())
}

fn drop_tags(doc: &mut Document, warnings: &mut Vec<String>) -> Result<(), String> {
    let cat = doc.catalog_mut().map_err(|e| e.to_string())?;
    if cat.remove(b"StructTreeRoot").is_some() {
        cat.remove(b"MarkInfo");
        warnings.push("Removed structure tags because the page tree changed".into());
    }
    Ok(())
}

pub fn retain(
    doc: &mut Document,
    numbers: &[u32],
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    let ids: Vec<_> = doc.page_iter().collect();
    let keep = select(&ids, numbers)?;
    if ids == keep {
        return Ok(());
    }
    let mut nav = Navigation::current(doc, &ids)?;
    flatten(doc, &keep)?;
    if keep.len() != ids.len() {
        if super::forms::inspect(doc)?
            .as_object()
            .is_some_and(|f| !f.is_empty())
        {
            return Err("Removing form pages requires flatten=true".into());
        }
        nav.filter(doc, &keep, warnings)?;
        streams::clean(doc, &keep, warnings)?;
        drop_tags(doc, warnings)?;
    }
    set_tree(doc, &keep)?;
    nav.save(doc, &keep)?;
    if keep.len() != ids.len() {
        let live: HashSet<_> = doc.traverse_objects(|_| {}).into_iter().collect();
        let selected: HashSet<_> = keep.iter().copied().collect();
        if ids
            .iter()
            .any(|id| !selected.contains(id) && live.contains(id))
        {
            return Err(
                "Discarded page still referenced by a document feature. Sanitize a copy first"
                    .into(),
            );
        }
    }
    Ok(())
}

pub(super) fn import(doc: &mut Document, mut other: Document) -> Result<Vec<ObjectId>, String> {
    other.prune_objects();
    other.renumber_objects_with(doc.max_id.checked_add(1).ok_or("Object number overflow")?);
    let ids: Vec<_> = other.page_iter().collect();
    flatten(&mut other, &ids)?;
    doc.max_id = other.max_id;
    doc.version = doc.version.clone().max(other.version);
    doc.objects.extend(other.objects);
    Ok(ids)
}

pub fn insert(
    doc: &mut Document,
    others: impl IntoIterator<Item = Result<Document, String>>,
    at: Option<usize>,
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    let mut ids: Vec<_> = doc.page_iter().collect();
    let mut pos = at.unwrap_or(ids.len());
    if pos > ids.len() {
        return Err("Insertion position outside document".into());
    }
    let mut nav = Navigation::current(doc, &ids)?;
    flatten(doc, &ids)?;
    drop_tags(doc, warnings)?;
    for other in others {
        let mut other = other?;
        writable(&other)?;
        if super::forms::inspect(&other)?
            .as_object()
            .is_some_and(|f| !f.is_empty())
        {
            return Err("Merging interactive forms requires flatten=true".into());
        }
        drop_tags(&mut other, warnings)?;
        other.prune_objects();
        other.renumber_objects_with(doc.max_id.checked_add(1).ok_or("Object number overflow")?);
        let added: Vec<_> = other.page_iter().collect();
        let mut extra = Navigation::current(&other, &added)?;
        extra.filter(&mut other, &added, warnings)?;
        nav.merge(extra, warnings)?;
        flatten(&mut other, &added)?;
        doc.max_id = other.max_id;
        doc.version = doc.version.clone().max(other.version);
        doc.objects.extend(other.objects);
        let n = added.len();
        ids.splice(pos..pos, added);
        pos += n;
    }
    set_tree(doc, &ids)?;
    nav.save(doc, &ids)
}

fn overlay(
    doc: &mut Document,
    target: ObjectId,
    source: ObjectId,
    geometry: &Geometry,
) -> Result<(), String> {
    let contents = streams::page_data(doc, source)?;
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
    if let Some(annots) = super::navigation::annotations(doc, source) {
        let mut links = super::navigation::annotations(doc, target).unwrap_or_default();
        let transform = hayro::kurbo::Affine::new(geometry.transform().map(f64::from));
        for a in annots {
            let mut d = doc
                .dereference(&a)
                .and_then(|(_, o)| o.as_dict())
                .cloned()
                .map_err(|e| e.to_string())?;
            if d.has(b"Dest") {
                return Err("Use the link operation for internal overlay links".into());
            }
            if let Some(r) = super::navigation::rect(doc, &d, b"Rect") {
                d.set(
                    "Rect",
                    super::editing::array(transform.transform_rect_bbox(r)),
                );
            }
            d.set("P", target);
            links.push(doc.add_object(d).into());
        }
        doc.get_dictionary_mut(target)
            .map_err(|e| e.to_string())?
            .set("Annots", links);
    }
    place_form(doc, target, form_id, [1., 0., 0., 1., 0., 0.])
}

pub(super) fn place_form(
    doc: &mut Document,
    target: ObjectId,
    form_id: ObjectId,
    [a, b, c, d, e, f]: [f32; 6],
) -> Result<(), String> {
    let mut resources = streams::resources(doc, target)?;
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
    let paint = format!("\nQ\nq {a} {b} {c} {d} {e} {f} cm /{name} Do Q\n");
    streams.push(
        doc.add_object(Stream::new(dictionary! {}, paint.into_bytes()))
            .into(),
    );
    let page = doc.get_dictionary_mut(target).map_err(|e| e.to_string())?;
    page.set("Contents", streams);
    page.set("Resources", resources);
    Ok(())
}

pub fn edit(
    doc: &mut Document,
    operations: &[Value],
    flatten: bool,
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    for (i, op) in operations.iter().enumerate() {
        let ids: Vec<_> = doc.page_iter().collect();
        let kind = op["op"].as_str().unwrap();
        if matches!(kind, "sanitize" | "redact") && i + 1 != operations.len() {
            return Err("Rasterization must be the final edit".into());
        }
        if !matches!(
            kind,
            "rotate" | "overlay" | "crop" | "resize" | "replace_text"
        ) {
            super::editing::apply(doc, op, &ids, flatten, warnings)?;
            continue;
        }
        let numbers: Vec<_> = if let Some(list) = op["pages"].as_array() {
            list.iter().map(|n| n.as_f64().unwrap() as u32).collect()
        } else {
            (1..=ids.len() as u32).collect()
        };
        let targets = select(&ids, &numbers)?;
        match kind {
            "rotate" => {
                let degrees = op["degrees"].as_f64().unwrap() as i64;
                for id in targets {
                    let angle = (rotation(doc, id)? + degrees).rem_euclid(360);
                    doc.get_dictionary_mut(id)
                        .map_err(|e| e.to_string())?
                        .set("Rotate", angle);
                }
            }
            "overlay" => {
                let items = op["items"].as_array().unwrap();
                let sizes = targets
                    .iter()
                    .map(|&id| Geometry::new(doc, id))
                    .collect::<Result<Vec<_>, _>>()?;
                let specs = numbers
                    .iter()
                    .zip(&sizes)
                    .map(|(&number, g)| (number as usize, g.width, g.height, items.as_slice()));
                let layer = compose(specs, ids.len(), warnings)?;
                let sources = import(doc, layer)?;
                for ((target, source), geometry) in targets.into_iter().zip(sources).zip(&sizes) {
                    overlay(doc, target, source, geometry)?;
                }
            }
            "replace_text" => super::editing::replace_text(doc, &targets, op, warnings)?,
            _ => {
                for id in targets {
                    super::editing::geometry(doc, id, op)?
                }
            }
        }
    }
    Ok(())
}

pub fn save(mut doc: Document, metadata: Option<&Value>) -> Result<Vec<u8>, String> {
    if let Some(values) = metadata.and_then(Value::as_object) {
        xmp::update(&mut doc, values)?;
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
