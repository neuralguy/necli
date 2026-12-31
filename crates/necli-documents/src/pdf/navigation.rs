use super::{pages::Geometry, preview::bounds};
use lopdf::{dictionary, Dictionary, Document, Object, ObjectId, Stream};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

type Entries = BTreeMap<Vec<u8>, Object>;

fn decoded_key(bytes: &[u8]) -> String {
    if let Some(utf8) = bytes.strip_prefix(b"\xEF\xBB\xBF") {
        return String::from_utf8_lossy(utf8).into_owned();
    }
    lopdf::decode_text_string(&Object::string_literal(bytes))
        .unwrap_or_else(|_| String::from_utf8_lossy(bytes).into_owned())
}

fn attachment_key(files: &Entries, name: &str) -> Option<Vec<u8>> {
    files.keys().find(|k| decoded_key(k) == name).cloned()
}
fn dict<'a>(doc: &'a Document, d: &'a Dictionary, key: &[u8]) -> Option<&'a Dictionary> {
    d.get_deref(key, doc).and_then(Object::as_dict).ok()
}
fn key(o: &Object) -> Option<&[u8]> {
    o.as_str().or_else(|_| o.as_name()).ok()
}
fn tree(doc: &Document, root: &Dictionary, kind: &[u8]) -> Result<Vec<(Object, Object)>, String> {
    let mut stack = vec![root];
    let mut seen = HashSet::new();
    let mut entries = Vec::new();
    while let Some(node) = stack.pop() {
        if !seen.insert(node as *const Dictionary) {
            return Err("Cycle in PDF name or number tree".into());
        }
        if let Ok(kids) = node.get_deref(b"Kids", doc).and_then(Object::as_array) {
            for k in kids {
                stack.push(
                    doc.dereference(k)
                        .and_then(|(_, o)| o.as_dict())
                        .map_err(|e| e.to_string())?,
                );
            }
        }
        if let Ok(pairs) = node.get_deref(kind, doc).and_then(Object::as_array) {
            if pairs.len() % 2 != 0 {
                return Err("Odd number of name tree entries".into());
            }
            for pair in pairs.chunks_exact(2) {
                entries.push((pair[0].clone(), pair[1].clone()));
            }
        }
    }
    Ok(entries)
}

fn entries(doc: &Document, cat: &Dictionary, kind: &[u8]) -> Result<Entries, String> {
    let mut result = Entries::new();
    if kind == b"Dests" {
        if let Some(d) = dict(doc, cat, b"Dests") {
            result.extend(d.iter().map(|(k, v)| (k.clone(), v.clone())));
        }
    }
    if let Some(root) = dict(doc, cat, b"Names").and_then(|n| dict(doc, n, kind)) {
        for (k, v) in tree(doc, root, b"Names")? {
            if let Some(k) = key(&k) {
                result.insert(k.to_vec(), v);
            }
        }
    }
    Ok(result)
}
fn set_entries(doc: &mut Document, kind: &str, entries: Entries) -> Result<(), String> {
    let mut names = dict(doc, doc.catalog().map_err(|e| e.to_string())?, b"Names")
        .cloned()
        .unwrap_or_default();
    if entries.is_empty() {
        names.remove(kind.as_bytes());
    } else {
        let values = entries
            .into_iter()
            .flat_map(|(k, v)| [Object::string_literal(k), v])
            .collect::<Vec<_>>();
        names.set(kind, dictionary! {"Names"=>values});
    }
    let cat = doc.catalog_mut().map_err(|e| e.to_string())?;
    if kind == "Dests" {
        cat.remove(b"Dests");
    }
    if names.is_empty() {
        cat.remove(b"Names");
    } else {
        cat.set("Names", names);
    }
    Ok(())
}
fn resolve(doc: &Document, entries: &Entries, o: &Object) -> Option<Vec<Object>> {
    let mut current = o;
    for _ in 0..8 {
        let (_, v) = doc.dereference(current).ok()?;
        match v {
            Object::Array(a) => return Some(a.clone()),
            Object::Dictionary(d) => current = d.get(b"D").ok()?,
            _ => current = entries.get(key(v)?)?,
        }
    }
    None
}
fn local<'a>(doc: &'a Document, d: &'a Dictionary) -> Option<&'a Object> {
    if let Ok(dest) = d.get(b"Dest") {
        return Some(dest);
    }
    let action = dict(doc, d, b"A")?;
    if action.get(b"S").and_then(Object::as_name).ok() == Some(b"GoTo") {
        return action.get(b"D").ok();
    }
    None
}
fn target(a: &[Object]) -> Option<ObjectId> {
    if a.len() < 2 || a[1].as_name().is_err() {
        return None;
    }
    a.first()?.as_reference().ok()
}

#[derive(Default)]
struct Outline {
    data: Dictionary,
    kids: Vec<Outline>,
}
fn outlines(
    doc: &Document,
    parent: &Dictionary,
    depth: usize,
    seen: &mut HashSet<ObjectId>,
) -> Result<Vec<Outline>, String> {
    if depth > 64 {
        return Err("PDF outline nesting exceeds 64".into());
    }
    let mut result = Vec::new();
    let mut node = parent.get(b"First").and_then(Object::as_reference).ok();
    while let Some(id) = node {
        if !seen.insert(id) {
            return Err("Cycle in PDF outlines".into());
        }
        let d = doc.get_dictionary(id).map_err(|e| e.to_string())?;
        result.push(Outline {
            data: d.clone(),
            kids: outlines(doc, d, depth + 1, seen)?,
        });
        node = d.get(b"Next").and_then(Object::as_reference).ok();
    }
    Ok(result)
}
fn write_outlines(
    doc: &mut Document,
    parent: ObjectId,
    data: &mut Dictionary,
    items: Vec<Outline>,
) -> usize {
    let ids: Vec<_> = items.iter().map(|_| doc.new_object_id()).collect();
    let open = data.get(b"Count").and_then(Object::as_i64).unwrap_or(0) >= 0;
    let mut count = ids.len();
    for k in ["First", "Last", "Count"] {
        data.remove(k.as_bytes());
    }
    for (i, item) in items.into_iter().enumerate() {
        let mut d = item.data;
        d.remove(b"Next");
        d.remove(b"Prev");
        d.set("Parent", parent);
        if i > 0 {
            d.set("Prev", ids[i - 1]);
        }
        if let Some(&next) = ids.get(i + 1) {
            d.set("Next", next);
        }
        count += write_outlines(doc, ids[i], &mut d, item.kids);
        doc.objects.insert(ids[i], d.into());
    }
    if let (Some(&first), Some(&last)) = (ids.first(), ids.last()) {
        data.set("First", first);
        data.set("Last", last);
        data.set("Count", if open { count as i64 } else { -(count as i64) });
    }
    if open {
        count
    } else {
        0
    }
}

#[derive(Default)]
pub(super) struct Navigation {
    names: Entries,
    files: Entries,
    labels: HashMap<ObjectId, Dictionary>,
    outlines: Vec<Outline>,
}
impl Navigation {
    pub fn load(doc: &Document, cat: &Dictionary, ids: &[ObjectId]) -> Result<Self, String> {
        let mut nav = Self {
            names: entries(doc, cat, b"Dests")?,
            files: entries(doc, cat, b"EmbeddedFiles")?,
            ..Default::default()
        };
        if let Some(root) = dict(doc, cat, b"Outlines") {
            nav.outlines = outlines(doc, root, 0, &mut HashSet::new())?;
        }
        if let Some(root) = dict(doc, cat, b"PageLabels") {
            let mut labels = BTreeMap::new();
            for (k, v) in tree(doc, root, b"Nums")? {
                let index = k.as_i64().map_err(|e| e.to_string())? as usize;
                labels.insert(
                    index,
                    doc.dereference(&v)
                        .and_then(|(_, o)| o.as_dict())
                        .map_err(|e| e.to_string())?
                        .clone(),
                );
            }
            for (i, &id) in ids.iter().enumerate() {
                if let Some((&start, d)) = labels.range(..=i).next_back() {
                    let mut label = d.clone();
                    if d.has(b"S") {
                        label.set(
                            "St",
                            d.get(b"St")
                                .and_then(Object::as_i64)
                                .unwrap_or(1)
                                .saturating_add((i - start) as i64),
                        );
                    }
                    nav.labels.insert(id, label);
                }
            }
        }
        Ok(nav)
    }
    pub fn current(doc: &Document, ids: &[ObjectId]) -> Result<Self, String> {
        Self::load(doc, doc.catalog().map_err(|e| e.to_string())?, ids)
    }
    pub fn merge(&mut self, other: Self, warnings: &mut Vec<String>) -> Result<(), String> {
        for (source, dest) in [
            (other.names, &mut self.names),
            (other.files, &mut self.files),
        ] {
            for (key, value) in source {
                let mut name = key;
                if dest.contains_key(&name) {
                    let original = decoded_key(&name);
                    for i in 2u64.. {
                        let renamed = format!("{original}-{i}");
                        let bytes = lopdf::text_string(&renamed)
                            .as_str()
                            .map_err(|e| e.to_string())?
                            .to_vec();
                        if !dest.contains_key(&bytes) {
                            if warnings.len() < 20 {
                                warnings.push(format!("Renamed duplicate name to {renamed}"));
                            }
                            name = bytes;
                            break;
                        }
                    }
                }
                dest.insert(name, value);
            }
        }
        self.outlines.extend(other.outlines);
        self.labels.extend(other.labels);
        Ok(())
    }
    pub fn add_bookmark(&mut self, title: &str, page: ObjectId, level: usize) {
        let mut list = &mut self.outlines;
        for _ in 1..level {
            if list.is_empty() {
                break;
            }
            list = &mut list.last_mut().unwrap().kids;
        }
        list.push(Outline{data:dictionary!{"Title"=>lopdf::text_string(title),"Dest"=>vec![page.into(),"Fit".into()]},kids:vec![]});
    }
    fn adjust(
        doc: &Document,
        d: &mut Dictionary,
        names: &Entries,
        keep: &HashSet<ObjectId>,
    ) -> bool {
        let Some(dest) = local(doc, d) else {
            return true;
        };
        let Some(a) =
            resolve(doc, names, dest).filter(|a| target(a).is_some_and(|p| keep.contains(&p)))
        else {
            return false;
        };
        d.remove(b"A");
        d.set("Dest", a);
        true
    }
    pub fn filter(
        &mut self,
        doc: &mut Document,
        ids: &[ObjectId],
        warnings: &mut Vec<String>,
    ) -> Result<(), String> {
        let keep: HashSet<_> = ids.iter().copied().collect();
        fn fix(
            doc: &Document,
            list: &mut Vec<Outline>,
            names: &Entries,
            keep: &HashSet<ObjectId>,
            removed: &mut usize,
        ) {
            list.retain_mut(|item| {
                fix(doc, &mut item.kids, names, keep, removed);
                if Navigation::adjust(doc, &mut item.data, names, keep) {
                    return true;
                }
                *removed += 1;
                item.data.remove(b"A");
                item.data.remove(b"Dest");
                !item.kids.is_empty()
            });
        }
        let mut removed = 0;
        fix(doc, &mut self.outlines, &self.names, &keep, &mut removed);
        for &id in ids {
            let Some(mut array) = annotations(doc, id) else {
                continue;
            };
            array.retain_mut(|entry| {
                let Ok((oid, Object::Dictionary(d))) = doc.dereference(entry) else {
                    return true;
                };
                if local(doc, d).is_none() {
                    return true;
                }
                let mut d = d.clone();
                if !Self::adjust(doc, &mut d, &self.names, &keep) {
                    removed += 1;
                    return false;
                }
                if let Some(oid) = oid {
                    doc.objects.insert(oid, d.into());
                } else {
                    *entry = d.into()
                }
                true
            });
            doc.get_dictionary_mut(id)
                .map_err(|e| e.to_string())?
                .set("Annots", array);
        }
        if let Ok(action) = doc
            .catalog()
            .and_then(|cat| cat.get_deref(b"OpenAction", doc))
        {
            let local = match action {
                Object::Dictionary(d)
                    if d.get(b"S").and_then(Object::as_name).ok() == Some(b"GoTo") =>
                {
                    d.get(b"D").ok()
                }
                Object::Dictionary(_) => None,
                o => Some(o),
            };
            if let Some(dest) = local {
                let resolved = resolve(doc, &self.names, dest)
                    .filter(|a| target(a).is_some_and(|p| keep.contains(&p)));
                let cat = doc.catalog_mut().map_err(|e| e.to_string())?;
                if let Some(a) = resolved {
                    cat.set("OpenAction", a);
                } else {
                    cat.remove(b"OpenAction");
                    removed += 1;
                }
            }
        }
        let before = self.names.len();
        let valid = self
            .names
            .iter()
            .filter_map(|(key, value)| {
                resolve(doc, &self.names, value)
                    .filter(|a| target(a).is_some_and(|p| keep.contains(&p)))
                    .map(|a| (key.clone(), Object::Array(a)))
            })
            .collect();
        self.names = valid;
        removed += before - self.names.len();
        if removed > 0 {
            warnings.push(format!(
                "Removed {removed} destinations or links to missing pages"
            ));
        }
        Ok(())
    }
    pub fn save(self, doc: &mut Document, ids: &[ObjectId]) -> Result<(), String> {
        set_entries(doc, "Dests", self.names)?;
        set_entries(doc, "EmbeddedFiles", self.files)?;
        let mut nums = Vec::new();
        if !self.labels.is_empty() {
            for (i, id) in ids.iter().enumerate() {
                if let Some(label) = self.labels.get(id) {
                    nums.extend([Object::Integer(i as i64), label.clone().into()]);
                } else if i == 0 || self.labels.contains_key(&ids[i - 1]) {
                    nums.extend([
                        Object::Integer(i as i64),
                        dictionary! {"S"=>"D","St"=>i as i64+1}.into(),
                    ]);
                }
            }
        }
        let root = if self.outlines.is_empty() {
            None
        } else {
            let id = doc.new_object_id();
            let mut d = dictionary! {"Type"=>"Outlines"};
            write_outlines(doc, id, &mut d, self.outlines);
            doc.objects.insert(id, d.into());
            Some(id)
        };
        let cat = doc.catalog_mut().map_err(|e| e.to_string())?;
        if let Some(id) = root {
            cat.set("Outlines", id);
        } else {
            cat.remove(b"Outlines");
        }
        if nums.is_empty() {
            cat.remove(b"PageLabels");
        } else {
            cat.set("PageLabels", dictionary! {"Nums"=>nums});
        }
        Ok(())
    }
    fn page(&self, doc: &Document, o: &Object, index: &HashMap<ObjectId, usize>) -> Option<usize> {
        resolve(doc, &self.names, o)
            .and_then(|a| target(&a))
            .and_then(|id| index.get(&id).copied())
    }
    pub fn describe(
        &self,
        doc: &Document,
        ids: &[ObjectId],
        pages: &mut [Value],
        errors: &mut Vec<String>,
    ) -> Value {
        let index = ids
            .iter()
            .enumerate()
            .map(|(i, &id)| (id, i + 1))
            .collect::<HashMap<_, _>>();
        let mut stack = self
            .outlines
            .iter()
            .rev()
            .map(|b| (1, b))
            .collect::<Vec<_>>();
        let mut bookmarks = Vec::new();
        while let Some((level, b)) = stack.pop() {
            let title = b
                .data
                .get_deref(b"Title", doc)
                .and_then(lopdf::decode_text_string)
                .unwrap_or_default();
            let dest = local(doc, &b.data);
            let number = dest.and_then(|o| self.page(doc, o, &index));
            if dest.is_some() && number.is_none() {
                errors.push(format!("Broken bookmark: {title}"))
            }
            bookmarks.push(json!({"title":title,"page":number,"level":level}));
            stack.extend(b.kids.iter().rev().map(|c| (level + 1, c)));
        }
        for (k, v) in &self.names {
            if self.page(doc, v, &index).is_none() {
                errors.push(format!(
                    "Invalid destination: {}",
                    String::from_utf8_lossy(k)
                ))
            }
        }
        for p in pages {
            let number = p["page"].as_u64().unwrap() as usize;
            let id = ids[number - 1];
            let mut details = Vec::new();
            if let Some(label) = self.labels.get(&id) {
                p["label"] = json!({"prefix":label.get(b"P").and_then(lopdf::decode_text_string).unwrap_or_default(),"style":label.get(b"S").and_then(Object::as_name).ok().map(String::from_utf8_lossy),"number":label.get(b"St").and_then(Object::as_i64).ok()});
            }
            let geom = Geometry::new(doc, id).ok();
            for (i, obj) in annotations(doc, id).unwrap_or_default().iter().enumerate() {
                let Ok((_, Object::Dictionary(d))) = doc.dereference(obj) else {
                    errors.push(format!("Page {number}: invalid annotation {}", i + 1));
                    continue;
                };
                let kind = String::from_utf8_lossy(
                    d.get(b"Subtype")
                        .and_then(Object::as_name)
                        .unwrap_or(b"Unknown"),
                );
                let mut a = json!({"annotation":i+1,"type":kind});
                if let (Some(g), Some(r)) = (geom, rect(doc, d, b"Rect")) {
                    a["bbox"] = json!(bounds(g.to_pdf().inverse().transform_rect_bbox(r)));
                }
                if let Some(dest) = local(doc, d) {
                    a["page"] = json!(self.page(doc, dest, &index));
                    if a["page"].is_null() {
                        errors.push(format!(
                            "Page {number}: broken destination in annotation {}",
                            i + 1
                        ))
                    }
                }
                if let Some(uri) = dict(doc, d, b"A")
                    .and_then(|a| a.get(b"URI").and_then(lopdf::decode_text_string).ok())
                {
                    a["uri"] = uri.into()
                }
                if let Ok(text) = d.get(b"Contents").and_then(lopdf::decode_text_string) {
                    a["text"] = text.into()
                }
                details.push(a);
            }
            p["annotations"] = details.into();
        }
        let files = self
            .files
            .keys()
            .map(|k| decoded_key(k))
            .collect::<Vec<_>>();
        json!({"bookmarks":bookmarks,"namedDestinations":self.names.len(),"attachments":files})
    }
}

pub(super) fn annotations(doc: &Document, id: ObjectId) -> Option<Vec<Object>> {
    doc.get_dictionary(id)
        .and_then(|p| p.get_deref(b"Annots", doc))
        .and_then(Object::as_array)
        .cloned()
        .ok()
}
pub(super) fn rect(doc: &Document, d: &Dictionary, key: &[u8]) -> Option<hayro::kurbo::Rect> {
    let a = d.get_deref(key, doc).and_then(Object::as_array).ok()?;
    let num = |i: usize| {
        doc.dereference(a.get(i)?)
            .and_then(|(_, o)| o.as_float())
            .ok()
            .map(f64::from)
    };
    Some(hayro::kurbo::Rect::new(num(0)?, num(1)?, num(2)?, num(3)?).abs())
}

pub(super) fn attachment(
    doc: &mut Document,
    name: &str,
    data: Option<Vec<u8>>,
) -> Result<(), String> {
    let mut files = entries(
        doc,
        doc.catalog().map_err(|e| e.to_string())?,
        b"EmbeddedFiles",
    )?;
    let existing = attachment_key(&files, name);
    if let Some(data) = data {
        if data.len() > super::streams::MAX_BYTES {
            return Err("Attachment exceeds 32 MiB".into());
        }
        if existing.is_some() {
            return Err(format!("Duplicate attachment {name}"));
        }
        let key = lopdf::text_string(name);
        let bytes = key.as_str().map_err(|e| e.to_string())?.to_vec();
        let file = doc.add_object(Stream::new(dictionary! {"Type"=>"EmbeddedFile"}, data));
        let spec=doc.add_object(dictionary!{"Type"=>"Filespec","F"=>key.clone(),"UF"=>key,"EF"=>dictionary!{"F"=>file,"UF"=>file}});
        files.insert(bytes, spec.into());
    } else {
        let key = existing.ok_or_else(|| format!("Unknown attachment {name}"))?;
        files.remove(&key);
    }
    set_entries(doc, "EmbeddedFiles", files)
}

pub fn extract_attachment(doc: &Document, name: &str) -> Result<Vec<u8>, String> {
    let files = entries(
        doc,
        doc.catalog().map_err(|e| e.to_string())?,
        b"EmbeddedFiles",
    )?;
    let key = attachment_key(&files, name).ok_or_else(|| format!("Unknown attachment {name}"))?;
    let spec = &files[&key];
    let stream = doc
        .dereference(spec)
        .and_then(|(_, o)| o.as_dict())
        .and_then(|d| d.get_deref(b"EF", doc))
        .and_then(Object::as_dict)
        .and_then(|d| d.get_deref(b"UF", doc).or_else(|_| d.get_deref(b"F", doc)))
        .and_then(Object::as_stream)
        .map_err(|e| e.to_string())?;
    super::streams::decode(stream)
}
