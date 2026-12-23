use super::super::office_json::{read_parts, write_parts, Options};
use super::{
    constants::R_NS,
    models::SlideSize,
    xmlutil::{attr_int, close_start, local, parse_xml, xml_escape_attr},
};
use indexmap::IndexMap;
use std::collections::BTreeSet;
pub const REL_NS: &str = "http://schemas.openxmlformats.org/package/2006/relationships";
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Relationship {
    pub id: String,
    pub r#type: String,
    pub target: String,
    pub target_mode: Option<String>,
}
impl Relationship {
    pub fn external(&self) -> bool {
        self.target_mode.as_deref() == Some("External")
    }
}
pub type Relationships = IndexMap<String, Relationship>;
pub fn rels_path_for(path: &str) -> String {
    match path {
        "" | "/" => "_rels/.rels".into(),
        _ => {
            if let Some((dir, name)) = path.rsplit_once('/') {
                format!("{dir}/_rels/{name}.rels")
            } else {
                format!("_rels/{path}.rels")
            }
        }
    }
}
fn segments(path: &str) -> Vec<&str> {
    path.split('/')
        .filter(|s| !matches!(*s, "" | "."))
        .collect()
}
pub fn resolve_target(base: &str, target: &str) -> String {
    if target.starts_with('/') {
        return target.trim_start_matches('/').into();
    }
    let mut parts = segments(base);
    parts.pop();
    for part in segments(target) {
        if part == ".." {
            parts.pop();
        } else {
            parts.push(part)
        }
    }
    parts.join("/")
}
pub fn relative_target(base: &str, target: &str) -> String {
    let mut parts = segments(base);
    parts.pop();
    let dest = segments(target);
    let same = parts.iter().zip(&dest).take_while(|(a, b)| a == b).count();
    let mut out = vec![".."; parts.len() - same];
    out.extend_from_slice(&dest[same..]);
    out.join("/")
}
#[derive(Default, Clone, Debug)]
pub struct PackageArchive {
    pub entries: IndexMap<String, Vec<u8>>,
    entry_info: Options,
}
#[derive(Default, Clone, Debug)]
pub struct SlideChain {
    pub layout_path: Option<String>,
    pub master_path: Option<String>,
    pub theme_path: Option<String>,
}
impl PackageArchive {
    pub fn new(entries: IndexMap<String, Vec<u8>>) -> Self {
        Self {
            entries,
            entry_info: Default::default(),
        }
    }
    pub fn open(data: &[u8]) -> Result<Self, String> {
        let (entries, entry_info) = read_parts(data, true)?;
        Ok(Self {
            entries,
            entry_info,
        })
    }
    pub fn read_bytes(&self, path: &str) -> Option<&[u8]> {
        self.entries.get(path).map(Vec::as_slice)
    }
    pub fn read_text(&self, path: &str) -> Result<Option<&str>, String> {
        self.read_bytes(path)
            .map(std::str::from_utf8)
            .transpose()
            .map_err(|e| e.to_string())
    }
    pub fn write_text(&mut self, path: &str, content: impl AsRef<str>) {
        self.entries
            .insert(path.into(), content.as_ref().as_bytes().to_vec());
    }
    pub fn read_rels(&self, owner: &str) -> Result<Relationships, String> {
        let mut out = Relationships::new();
        let Some(xml) = self.read_text(&rels_path_for(owner))? else {
            return Ok(out);
        };
        let n = parse_xml(xml).map_err(|_| format!("Malformed relationships for {owner}"))?;
        for c in n.tags().filter(|n| local(&n.name) == "Relationship") {
            let attribute = |k: &str| {
                c.attr(k)
                    .map(str::to_owned)
                    .ok_or_else(|| format!("Malformed relationships for {owner}: missing {k}"))
            };
            let rel = Relationship {
                id: attribute("Id")?,
                r#type: attribute("Type")?,
                target: attribute("Target")?,
                target_mode: c.attr("TargetMode").map(str::to_owned),
            };
            out.insert(rel.id.clone(), rel);
        }
        Ok(out)
    }
    pub fn write_rels(&mut self, owner: &str, rels: &Relationships) {
        let mut xml = format!(
            r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?><ns0:Relationships xmlns:ns0="{REL_NS}">"#
        );
        for rel in rels.values() {
            let mode = rel
                .target_mode
                .as_deref()
                .map(|s| format!(" TargetMode=\"{}\"", xml_escape_attr(s)))
                .unwrap_or_default();
            xml.push_str(&format!(
                r#"<ns0:Relationship Id="{}" Type="{}" Target="{}"{mode} />"#,
                xml_escape_attr(&rel.id),
                xml_escape_attr(&rel.r#type),
                xml_escape_attr(&rel.target)
            ))
        }
        xml.push_str("</ns0:Relationships>");
        self.write_text(&rels_path_for(owner), xml);
    }
    pub fn relate(
        &mut self,
        owner: &str,
        kind: &str,
        target: &str,
        external: bool,
    ) -> Result<Relationship, String> {
        let mut rels = self.read_rels(owner)?;
        let typ = format!("{R_NS}/{kind}");
        let mode = external.then(|| "External".to_owned());
        let target = if external {
            target.to_owned()
        } else {
            relative_target(owner, target)
        };
        if let Some(r) = rels
            .values()
            .find(|r| r.r#type == typ && r.target == target && r.target_mode == mode)
        {
            return Ok(r.clone());
        }
        let mut num = 1;
        while rels.contains_key(&format!("rId{num}")) {
            num += 1
        }
        let r = Relationship {
            id: format!("rId{num}"),
            r#type: typ,
            target,
            target_mode: mode,
        };
        rels.insert(r.id.clone(), r.clone());
        self.write_rels(owner, &rels);
        Ok(r)
    }
    pub fn related_part(&self, owner: &str, kind: &str) -> Result<Option<String>, String> {
        let suffix = format!("/{kind}");
        Ok(self
            .read_rels(owner)?
            .values()
            .find(|r| !r.external() && r.r#type.ends_with(&suffix))
            .map(|r| resolve_target(owner, &r.target)))
    }
    pub fn next_part(&self, stem: &str, ext: &str) -> String {
        let mut n = 1;
        while self.entries.contains_key(&format!("{stem}{n}.{ext}")) {
            n += 1
        }
        format!("{stem}{n}.{ext}")
    }
    pub fn set_content_type(&mut self, part: &str, ty: &str) -> Result<(), String> {
        let path = "[Content_Types].xml";
        let xml = self
            .read_text(path)?
            .ok_or("[Content_Types].xml is missing")?;
        let root = parse_xml(xml)?;
        let name = format!("/{part}");
        if root.tags().any(|c| c.attr("PartName") == Some(&name)) {
            return Ok(());
        }
        let decl = format!(
            r#"<Override xmlns="http://schemas.openxmlformats.org/package/2006/content-types" PartName="{}" ContentType="{}"/>"#,
            xml_escape_attr(&name),
            xml_escape_attr(ty)
        );
        let close = close_start(xml, &root);
        let next = if root.open_end == root.end {
            format!(
                "{}>{decl}</{}>{}",
                &xml[..close - 2],
                root.name,
                &xml[close..]
            )
        } else {
            format!("{}{decl}{}", &xml[..close], &xml[close..])
        };
        self.write_text(path, next);
        Ok(())
    }
    pub fn invalid_theme_styles(&self) -> Result<Vec<String>, String> {
        let mut invalid = vec![];
        for path in self
            .entries
            .keys()
            .filter(|p| p.starts_with("ppt/theme/") && p.ends_with(".xml"))
        {
            let n = parse_xml(
                self.read_text(path)?
                    .unwrap()
                    .trim_start_matches('\u{feff}'),
            )?;
            if local(&n.name) != "theme" {
                continue;
            }
            for k in [
                "fillStyleLst",
                "lnStyleLst",
                "effectStyleLst",
                "bgFillStyleLst",
            ] {
                if n.path(&format!("a:themeElements/a:fmtScheme/a:{k}"))
                    .map_or(0, |p| p.tags().count())
                    < 3
                {
                    invalid.push(format!("{path}: {k} requires at least three styles"))
                }
            }
        }
        Ok(invalid)
    }
    pub fn missing_parts(&self) -> Result<Vec<String>, String> {
        let mut missing = [
            "[Content_Types].xml",
            "_rels/.rels",
            "ppt/presentation.xml",
            "ppt/_rels/presentation.xml.rels",
        ]
        .into_iter()
        .filter(|p| !self.entries.contains_key(*p))
        .map(str::to_owned)
        .collect::<BTreeSet<_>>();
        for path in self.entries.keys() {
            let Some(name) = path.strip_suffix(".rels") else {
                continue;
            };
            let owner = if name == "_rels/" {
                String::new()
            } else if let Some((dir, file)) = name.rsplit_once("/_rels/") {
                format!("{dir}/{file}")
            } else if let Some(file) = name.strip_prefix("_rels/") {
                file.into()
            } else {
                continue;
            };
            if !owner.is_empty() && !self.entries.contains_key(&owner) {
                missing.insert(owner);
                continue;
            }
            for rel in self.read_rels(&owner)?.values().filter(|r| !r.external()) {
                let target = resolve_target(&owner, rel.target.split('#').next().unwrap());
                if !self.entries.contains_key(&target) {
                    missing.insert(target);
                }
            }
        }
        Ok(missing.into_iter().collect())
    }
    pub fn read_presentation(&self) -> Result<(SlideSize, Vec<String>), String> {
        let path = "ppt/presentation.xml";
        let xml = self
            .read_text(path)?
            .ok_or("ppt/presentation.xml is missing")?;
        let n = parse_xml(xml).map_err(|_| "ppt/presentation.xml is malformed")?;
        let s = n.child("p:sldSz");
        let size = SlideSize {
            cx: attr_int(s, "cx", 9_144_000),
            cy: attr_int(s, "cy", 6_858_000),
        };
        let rels = self.read_rels(path)?;
        let mut slides = Vec::new();
        if let Some(list) = n.child("p:sldIdLst") {
            for item in list.tags() {
                let r = item
                    .attr("r:id")
                    .and_then(|k| rels.get(k))
                    .ok_or("presentation slide relationship is missing")?;
                if r.external() {
                    return Err("presentation slide relationship is external".into());
                }
                slides.push(resolve_target(path, &r.target));
            }
        }
        Ok((size, slides))
    }
    pub fn slide_layouts(&self) -> Result<IndexMap<String, Option<String>>, String> {
        let mut layouts = IndexMap::new();
        let path = "ppt/presentation.xml";
        for m in self
            .read_rels(path)?
            .values()
            .filter(|r| !r.external() && r.r#type.ends_with("/slideMaster"))
        {
            let master = resolve_target(path, &m.target);
            for r in self
                .read_rels(&master)?
                .values()
                .filter(|r| !r.external() && r.r#type.ends_with("/slideLayout"))
            {
                let layout = resolve_target(&master, &r.target);
                if let Some(xml) = self.read_text(&layout)? {
                    let n = parse_xml(xml)?;
                    layouts.insert(
                        layout,
                        n.child("p:cSld")
                            .and_then(|c| c.attr("name"))
                            .map(str::to_owned),
                    );
                }
            }
        }
        Ok(layouts)
    }
    pub fn resolve_slide_chain(&self, path: &str) -> Result<SlideChain, String> {
        let layout_path = self.related_part(path, "slideLayout")?;
        let master_path = layout_path
            .as_deref()
            .map(|p| self.related_part(p, "slideMaster"))
            .transpose()?
            .flatten();
        let theme_path = master_path
            .as_deref()
            .map(|p| self.related_part(p, "theme"))
            .transpose()?
            .flatten();
        Ok(SlideChain {
            layout_path,
            master_path,
            theme_path,
        })
    }
    pub fn to_bytes(&self) -> Result<Vec<u8>, String> {
        write_parts(&self.entries, &self.entry_info, false)
    }
}
