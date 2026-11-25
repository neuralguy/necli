use crate::xml::{self, P, R, REL};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{Cursor, Read, Write};
use zip::{write::FileOptions, ZipArchive, ZipWriter};

#[derive(Clone)]
pub struct PptxArchive {
    pub parts: BTreeMap<String, Vec<u8>>,
    pub original: Option<Vec<u8>>,
    pub changed: bool,
}
#[derive(Clone, Debug)]
pub struct Relationship {
    pub id: String,
    pub kind: String,
    pub target: String,
    pub mode: Option<String>,
}
impl PptxArchive {
    pub fn blank() -> Result<Self, String> {
        Self::open(include_bytes!("../assets/blank.pptx"))
    }
    pub fn open(data: &[u8]) -> Result<Self, String> {
        let mut zip =
            ZipArchive::new(Cursor::new(data)).map_err(|e| format!("invalid PPTX ZIP: {e}"))?;
        if zip.len() > 10_000 {
            return Err("too many PPTX archive parts".into());
        }
        let mut parts = BTreeMap::new();
        let mut total = 0usize;
        for idx in 0..zip.len() {
            let mut part = zip.by_index(idx).map_err(|e| e.to_string())?;
            if part.is_dir() {
                continue;
            }
            if part.size() > 64 * 1024 * 1024 {
                return Err(format!("PPTX part {} exceeds 64MB", part.name()));
            }
            total = total.saturating_add(part.size() as usize);
            if total > 256 * 1024 * 1024 {
                return Err("PPTX uncompressed archive exceeds 256MB".into());
            }
            let name = part.name().to_string();
            if name.starts_with('/')
                || name.split('/').any(|p| p == ".." || p.is_empty())
                || name.contains('\\')
            {
                return Err(format!("unsafe PPTX archive path: {name}"));
            }
            if parts.contains_key(&name) {
                return Err(format!("duplicate PPTX archive part: {name}"));
            }
            // Do not trust the ZIP header's uncompressed length: cap the
            // actual bytes read as well, to avoid pathological allocations.
            let mut bytes = Vec::new();
            (&mut part)
                .take(64 * 1024 * 1024 + 1)
                .read_to_end(&mut bytes)
                .map_err(|e| e.to_string())?;
            if bytes.len() > 64 * 1024 * 1024 {
                return Err(format!("PPTX part {name} exceeds 64MB"));
            }
            parts.insert(name, bytes);
        }
        if !parts.contains_key("ppt/presentation.xml") {
            return Err("ppt/presentation.xml missing".into());
        }
        Ok(Self {
            parts,
            original: Some(data.to_vec()),
            changed: false,
        })
    }
    pub fn bytes(&self, path: &str) -> Option<&[u8]> {
        self.parts.get(path).map(Vec::as_slice)
    }
    pub fn xml(&self, path: &str) -> Result<String, String> {
        let content = self.bytes(path).ok_or(format!("{path} is missing"))?;
        String::from_utf8(content.to_vec()).map_err(|e| format!("{path}: {e}"))
    }
    pub fn xml_opt(&self, path: &str) -> Option<String> {
        self.xml(path).ok()
    }
    pub fn put(&mut self, path: &str, contents: impl AsRef<[u8]>) {
        let contents = contents.as_ref();
        if self.parts.get(path).is_some_and(|prev| prev == contents) {
            return;
        }
        self.parts.insert(path.to_owned(), contents.to_vec());
        self.changed = true;
    }
    pub fn remove(&mut self, path: &str) {
        if self.parts.remove(path).is_some() {
            self.changed = true
        }
    }
    pub fn encode(&self) -> Result<Vec<u8>, String> {
        if !self.changed {
            if let Some(original) = &self.original {
                return Ok(original.clone());
            }
        }
        let mut writer = ZipWriter::new(Cursor::new(Vec::new()));
        for (name, data) in &self.parts {
            // Match Python PackageArchive.to_bytes(): compress the textual OOXML
            // parts, but store pictures and other binary ZIP parts verbatim.
            // Recompressing JPEG/PNG assets wastes CPU and often grows the PPTX.
            let extension = name
                .rsplit_once('.')
                .map(|(_, ext)| ext.to_ascii_lowercase());
            let compression = match extension.as_deref() {
                Some("xml" | "rels") => zip::CompressionMethod::Deflated,
                _ => zip::CompressionMethod::Stored,
            };
            let opts = FileOptions::default().compression_method(compression);
            writer.start_file(name, opts).map_err(|e| e.to_string())?;
            writer.write_all(data).map_err(|e| e.to_string())?;
        }
        Ok(writer.finish().map_err(|e| e.to_string())?.into_inner())
    }
    pub fn rels(&self, part: &str) -> Result<Vec<Relationship>, String> {
        let Some(raw) = self.xml_opt(&rels_path(part)) else {
            return Ok(Vec::new());
        };
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        Ok(doc
            .root_element()
            .children()
            .filter(|n| xml::is(*n, REL, "Relationship"))
            .filter_map(|n| {
                Some(Relationship {
                    id: n.attribute("Id")?.into(),
                    kind: n.attribute("Type")?.into(),
                    target: n.attribute("Target")?.into(),
                    mode: n.attribute("TargetMode").map(ToOwned::to_owned),
                })
            })
            .collect())
    }
    pub fn set_rels(&mut self, part: &str, relations: &[Relationship]) {
        let mut data=format!("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?><Relationships xmlns=\"{REL}\">");
        for rel in relations {
            let mode = rel
                .mode
                .as_ref()
                .map(|m| format!(" TargetMode=\"{}\"", xml::attr(m)))
                .unwrap_or_default();
            data.push_str(&format!(
                "<Relationship Id=\"{}\" Type=\"{}\" Target=\"{}\"{mode}/>",
                xml::attr(&rel.id),
                xml::attr(&rel.kind),
                xml::attr(&rel.target)
            ));
        }
        data.push_str("</Relationships>");
        self.put(&rels_path(part), data);
    }
    pub fn slide_paths(&self) -> Result<Vec<String>, String> {
        let pres = self.xml("ppt/presentation.xml")?;
        let parsed = roxmltree::Document::parse(&pres).map_err(|e| e.to_string())?;
        let rels = self.rels("ppt/presentation.xml")?;
        let mut out = Vec::new();
        for node in parsed.descendants().filter(|n| xml::is(*n, P, "sldId")) {
            let id = node
                .attribute((R, "id"))
                .ok_or("slide id relationship missing")?;
            let rel = rels
                .iter()
                .find(|rel| rel.id == id)
                .ok_or("slide relationship missing")?;
            let path = resolve("ppt/presentation.xml", &rel.target);
            if !self.parts.contains_key(&path) {
                return Err(format!("{path} is missing"));
            }
            out.push(path);
        }
        Ok(out)
    }
    pub fn size(&self) -> Result<Value, String> {
        let raw = self.xml("ppt/presentation.xml")?;
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        // Python PackageArchive.read_presentation() supplies these defaults
        // when p:sldSz or either of its attributes is absent.
        let sz = xml::descendant(doc.root_element(), P, "sldSz");
        Ok(json!({
            "cx": sz.and_then(|n| n.attribute("cx"))
                .and_then(|v| v.parse::<i64>().ok()).unwrap_or(9_144_000),
            "cy": sz.and_then(|n| n.attribute("cy"))
                .and_then(|v| v.parse::<i64>().ok()).unwrap_or(6_858_000)
        }))
    }
    pub fn next_slide(&self) -> String {
        let max = self
            .parts
            .keys()
            .filter_map(|path| {
                path.strip_prefix("ppt/slides/slide")?
                    .strip_suffix(".xml")?
                    .parse::<u64>()
                    .ok()
            })
            .max()
            .unwrap_or(0);
        format!("ppt/slides/slide{}.xml", max + 1)
    }
    pub fn set_slide_size(&mut self, cx: i64, cy: i64) -> Result<(), String> {
        if cx <= 0 || cy <= 0 {
            return Err("slide dimensions must be positive".into());
        }
        let raw = self.xml("ppt/presentation.xml")?;
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        let s = xml::descendant(doc.root_element(), P, "sldSz").ok_or("p:sldSz missing")?;
        let mut updated = raw.clone();
        updated.replace_range(s.range(), &format!("<p:sldSz cx=\"{cx}\" cy=\"{cy}\"/>"));
        self.put("ppt/presentation.xml", updated);
        Ok(())
    }
    pub fn append_slide(&mut self, after: usize, base: Option<&str>) -> Result<String, String> {
        let slides = self.slide_paths()?;
        if after >= slides.len() {
            return Err("slide index out of bounds".into());
        }
        let path = self.next_slide();
        let xml = if let Some(base) = base {
            self.xml(base)?
        } else {
            // The caller replaces this with the standard blank slide XML.
            // Do not require slide1.xml to exist: package slide part names are arbitrary.
            self.xml(&slides[after])?
        };
        self.put(&path, xml);
        // Python inserts a blank slide with exactly one layout relationship,
        // always named rId1, or with no relationships if its anchor has no
        // slide layout. Never synthesize an unrelated slideLayout1.xml link.
        let new_rels = self
            .rels(&slides[after])?
            .into_iter()
            .find(|rel| rel.kind.ends_with("/slideLayout"))
            .map(|rel| Relationship {
                id: "rId1".into(),
                kind: rel.kind,
                target: rel.target,
                mode: None,
            })
            .into_iter()
            .collect::<Vec<_>>();
        self.set_rels(&path, &new_rels);
        if let Some(original) = base {
            let base_rels = self
                .rels(original)?
                .into_iter()
                .filter(|r| !r.kind.ends_with("/notesSlide"))
                .collect::<Vec<_>>();
            self.set_rels(&path, &base_rels);
        }
        let mut presentation_rels = self.rels("ppt/presentation.xml")?;
        let max_rel = presentation_rels
            .iter()
            .filter_map(|r| r.id.strip_prefix("rId")?.parse::<u64>().ok())
            .max()
            .unwrap_or(0);
        let rel_id = format!("rId{}", max_rel + 1);
        presentation_rels.push(Relationship {
            id: rel_id.clone(),
            kind: format!("{R}/slide"),
            target: path.strip_prefix("ppt/").unwrap_or(&path).into(),
            mode: None,
        });
        self.set_rels("ppt/presentation.xml", &presentation_rels);
        let raw = self.xml("ppt/presentation.xml")?;
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        let ids = doc
            .descendants()
            .filter(|n| xml::is(*n, P, "sldId"))
            .collect::<Vec<_>>();
        let highest = ids
            .iter()
            .filter_map(|n| n.attribute("id")?.parse::<u64>().ok())
            .max()
            .unwrap_or(255);
        let anchor = ids.get(after).ok_or("anchor slide missing")?;
        let new = format!("<p:sldId id=\"{}\" r:id=\"{rel_id}\"/>", highest + 1);
        let mut updated = raw.clone();
        updated.insert_str(anchor.range().end, &new);
        self.put("ppt/presentation.xml", updated);
        self.ensure_override(
            &path,
            "application/vnd.openxmlformats-officedocument.presentationml.slide+xml",
        )?;
        Ok(path)
    }
    pub fn remove_slide(&mut self, index: usize) -> Result<String, String> {
        let paths = self.slide_paths()?;
        if paths.len() == 1 {
            return Err("cannot delete the last slide".into());
        }
        let path = paths.get(index).ok_or("slide index out of bounds")?.clone();
        let raw = self.xml("ppt/presentation.xml")?;
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        let ids = doc
            .descendants()
            .filter(|n| xml::is(*n, P, "sldId"))
            .collect::<Vec<_>>();
        let id = ids[index]
            .attribute((R, "id"))
            .ok_or("relationship id missing")?
            .to_owned();
        let mut updated = raw.clone();
        updated.replace_range(ids[index].range(), "");
        self.put("ppt/presentation.xml", updated);
        let rels = self
            .rels("ppt/presentation.xml")?
            .into_iter()
            .filter(|r| r.id != id)
            .collect::<Vec<_>>();
        self.set_rels("ppt/presentation.xml", &rels);
        self.remove(&path);
        self.remove(&rels_path(&path));
        let types = self.xml("[Content_Types].xml")?;
        let parsed = roxmltree::Document::parse(&types).map_err(|e| e.to_string())?;
        let target = format!("/{path}");
        let range = parsed
            .descendants()
            .find(|n| {
                n.is_element()
                    && n.tag_name().name() == "Override"
                    && n.attribute("PartName") == Some(target.as_str())
            })
            .map(|n| n.range());
        if let Some(range) = range {
            let mut updated = types.clone();
            updated.replace_range(range, "");
            self.put("[Content_Types].xml", updated);
        }
        Ok(path)
    }
    pub fn move_slide(&mut self, source: usize, destination: usize) -> Result<(), String> {
        let raw = self.xml("ppt/presentation.xml")?;
        let doc = roxmltree::Document::parse(&raw).map_err(|e| e.to_string())?;
        let ids = doc
            .descendants()
            .filter(|n| xml::is(*n, P, "sldId"))
            .collect::<Vec<_>>();
        if source >= ids.len() || destination >= ids.len() {
            return Err("slide index out of bounds".into());
        }
        let mut nodes = ids
            .iter()
            .map(|n| xml::raw(&raw, *n).to_string())
            .collect::<Vec<_>>();
        let moved = nodes.remove(source);
        nodes.insert(destination, moved);
        let list =
            xml::descendant(doc.root_element(), P, "sldIdLst").ok_or("slide id list missing")?;
        let range = list.range();
        let start = raw[range.clone()].find('>').unwrap_or(0) + range.start + 1;
        let end = raw[range.clone()].rfind("</").unwrap_or(0) + range.start;
        let mut updated = raw.clone();
        updated.replace_range(start..end, &nodes.join(""));
        self.put("ppt/presentation.xml", updated);
        Ok(())
    }
    pub fn ensure_override(&mut self, part: &str, mime: &str) -> Result<(), String> {
        let raw = self.xml("[Content_Types].xml")?;
        if raw.contains(&format!("PartName=\"/{part}\"")) {
            return Ok(());
        }
        let updated = raw.replace(
            "</Types>",
            &format!("<Override PartName=\"/{part}\" ContentType=\"{mime}\"/></Types>"),
        );
        self.put("[Content_Types].xml", updated);
        Ok(())
    }
    pub fn ensure_extension(&mut self, extension: &str, mime: &str) -> Result<(), String> {
        let raw = self.xml("[Content_Types].xml")?;
        if raw
            .to_ascii_lowercase()
            .contains(&format!("extension=\"{}\"", extension.to_ascii_lowercase()))
        {
            return Ok(());
        }
        let updated = raw.replace(
            "</Types>",
            &format!(
                "<Default Extension=\"{}\" ContentType=\"{}\"/></Types>",
                xml::attr(extension),
                xml::attr(mime)
            ),
        );
        self.put("[Content_Types].xml", updated);
        Ok(())
    }
}
pub fn rels_path(part: &str) -> String {
    if let Some((dir, name)) = part.rsplit_once('/') {
        format!("{dir}/_rels/{name}.rels")
    } else {
        format!("_rels/{part}.rels")
    }
}
pub fn resolve(base: &str, target: &str) -> String {
    if target.starts_with('/') {
        return target.trim_start_matches('/').into();
    }
    let mut out = base.split('/').collect::<Vec<_>>();
    out.pop();
    for s in target.split('/') {
        match s {
            "." | "" => {}
            ".." => {
                out.pop();
            }
            part => out.push(part),
        }
    }
    out.join("/")
}
pub fn relative(base: &str, target: &str) -> String {
    let left = base.split('/').collect::<Vec<_>>();
    let mut target_parts = target.split('/').collect::<Vec<_>>();
    let mut base_parts = left[..left.len() - 1].to_vec();
    while !base_parts.is_empty() && !target_parts.is_empty() && base_parts[0] == target_parts[0] {
        base_parts.remove(0);
        target_parts.remove(0);
    }
    format!(
        "{}{}",
        "../".repeat(base_parts.len()),
        target_parts.join("/")
    )
}
