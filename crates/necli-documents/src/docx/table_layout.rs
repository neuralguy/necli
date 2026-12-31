//! Targeted Word table edits. Split only direct XML children, retain every
//! unmodified span and stop at nested tables and complex fields.
use super::{
    generate::RevisionContext,
    generate::{
        paragraph_format_children, split_xml_children, table_cell_paragraphs_xml, table_width_xml,
        PPR_CHILD_ORDER,
    },
    serialization::paragraph_format_from_json,
    table_format::{
        border_model, border_xml, row_properties_xml, shading_xml, table_look_model,
        table_look_xml, table_width_properties, width_model, BORDER_SIDES,
    },
    table_structure::reshape_table,
    text_patch::patch_paragraph_texts,
    xml_utils::{escape_xml_attr as attr, root},
};
use crate::core::models::primitives::JsonMap;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

pub(super) struct Parts {
    open: String,
    pub children: Vec<(String, String)>,
    close: String,
}
impl Parts {
    pub fn join(self) -> String {
        self.open
            + &self
                .children
                .into_iter()
                .map(|(_, x)| x)
                .collect::<String>()
            + &self.close
    }
    fn set(&mut self, tag: &str, x: String, order: &[&str]) {
        let i = order.iter().position(|k| *k == tag).map_or(0, |i| i + 1);
        replace_child(&mut self.children, tag, x, &order[i..])
    }
    fn get(&self, tag: &str) -> Option<&str> {
        self.children
            .iter()
            .find(|(k, _)| k == tag)
            .map(|(_, x)| x.as_str())
    }
    fn patch(
        &mut self,
        tag: &str,
        order: &[&str],
        patch: impl FnOnce(&str) -> Result<String, String>,
    ) -> Result<(), String> {
        let default = format!("<{tag}/>");
        let value = patch(self.get(tag).unwrap_or(&default))?;
        self.set(tag, value, order);
        Ok(())
    }
}
pub(super) fn element_parts(xml: &str, tag: &str) -> Result<Parts, String> {
    let n = root(xml)?;
    if n.name != tag {
        return Err(format!("expected {tag}, got {}", n.name));
    }
    let open = &xml[..n.open_end];
    if let Some(prefix) = open.strip_suffix("/>") {
        return Ok(Parts {
            open: format!("{prefix}>"),
            children: vec![],
            close: format!("</{tag}>"),
        });
    }
    let end = xml.rfind("</").ok_or("missing closing tag")?;
    Ok(Parts {
        open: open.to_owned(),
        children: split_xml_children(&xml[n.open_end..end])?,
        close: xml[end..].to_owned(),
    })
}
pub(super) fn replace_child(
    children: &mut Vec<(String, String)>,
    tag: &str,
    x: String,
    before: &[&str],
) {
    if let Some((_, s)) = children.iter_mut().find(|(k, _)| k == tag) {
        *s = x;
        return;
    }
    let i = children
        .iter()
        .position(|(k, _)| !k.is_empty() && (before == ["*"] || before.contains(&k.as_str())))
        .unwrap_or(children.len());
    children.insert(i, (tag.to_owned(), x));
}
pub(super) fn patch_child(
    xml: &str,
    tag: &str,
    child: &str,
    patch: impl FnOnce(&str) -> Result<String, String>,
) -> Result<String, String> {
    let mut p = element_parts(xml, tag)?;
    p.patch(child, &["*"], patch)?;
    Ok(p.join())
}
fn map_children(
    xml: &str,
    parent: &str,
    child: &str,
    patch: &mut dyn FnMut(&str) -> Result<String, String>,
) -> Result<String, String> {
    let mut p = element_parts(xml, parent)?;
    if p.children.is_empty() {
        return Ok(xml.to_owned());
    }
    for (tag, part) in &mut p.children {
        if tag == child {
            *part = patch(part)?
        } else if tag == "w:sdt" {
            *part = map_children(part, tag, "w:sdtContent", &mut |content| {
                map_children(content, "w:sdtContent", child, patch)
            })?
        }
    }
    Ok(p.join())
}
fn patch_margins(xml: &str, tag: &str, settings: &Value) -> Result<String, String> {
    let mut p = element_parts(xml, tag)?;
    let sides: [&[&str]; 4] = [
        &["w:top"],
        &["w:left", "w:start"],
        &["w:bottom"],
        &["w:right", "w:end"],
    ];
    for (i, names) in sides.iter().enumerate() {
        let Some(value) = settings[&names[0][2..]].as_i64() else {
            continue;
        };
        let name = names
            .iter()
            .copied()
            .rev()
            .find(|k| p.get(k).is_some())
            .unwrap_or(names[0]);
        p.children
            .retain(|(n, _)| n == name || !names.contains(&n.as_str()));
        let before = sides[i + 1..]
            .iter()
            .flat_map(|group| group.iter().copied())
            .collect::<Vec<_>>();
        replace_child(&mut p.children, name, table_width_xml(name, value), &before);
    }
    Ok(p.join())
}
fn patch_paragraph_properties(xml: &str, values: &JsonMap) -> Result<String, String> {
    let mut p = element_parts(xml, "w:pPr")?;
    let groups: [&[&str]; 6] = [
        &["w:before", "w:beforeLines", "w:beforeAutospacing"],
        &["w:after", "w:afterLines", "w:afterAutospacing"],
        &["w:line", "w:lineRule"],
        &["w:left", "w:start", "w:leftChars", "w:startChars"],
        &["w:right", "w:end", "w:rightChars", "w:endChars"],
        &[
            "w:firstLine",
            "w:hanging",
            "w:firstLineChars",
            "w:hangingChars",
        ],
    ];
    for (tag, mut fragment) in
        paragraph_format_children(Some(&paragraph_format_from_json(values)?))?
    {
        if let Some(old) = p
            .get(&tag)
            .filter(|_| matches!(tag.as_str(), "w:spacing" | "w:ind"))
        {
            let mut attrs = root(old)?.attrs;
            let incoming = root(&fragment)?.attrs;
            for group in groups {
                if group.iter().any(|k| incoming.contains_key(*k)) {
                    attrs.retain(|k, _| !group.contains(&k.as_str()))
                }
            }
            attrs.extend(incoming);
            let mut x = format!("<{tag}");
            for (k, v) in attrs {
                x += &format!(r#" {k}="{}""#, attr(&v)?)
            }
            fragment = x + "/>";
        }
        p.set(&tag, fragment, PPR_CHILD_ORDER)
    }
    Ok(p.join())
}
fn patch_cell_text(xml: &str, text: &str) -> Result<String, String> {
    const ERROR:&str="cell text requires one paragraph with uniform, unstructured text. Use paras to replace the cell paragraphs";
    let mut p = element_parts(xml, "w:p")?;
    let mut styles = BTreeSet::new();
    let mut empty = None;
    let mut has_text = false;
    for (i, (tag, x)) in p.children.iter().enumerate() {
        if tag == "w:r" {
            let mut r = element_parts(x, tag)?;
            if r.children.iter().any(|(n, _)| {
                !matches!(n.as_str(), "" | "w:rPr" | "w:t" | "w:tab" | "w:br" | "w:cr")
            }) {
                return Err(ERROR.into());
            }
            styles.insert(r.get("w:rPr").map(str::to_owned));
            if r.children
                .iter()
                .any(|(n, _)| matches!(n.as_str(), "w:t" | "w:tab" | "w:br" | "w:cr"))
            {
                has_text = true
            } else {
                r.children.push(("w:t".into(), "<w:t/>".into()));
                empty = Some((i, r.join()))
            }
        } else if !matches!(tag.as_str(), "" | "w:pPr") {
            return Err(ERROR.into());
        }
    }
    if styles.len() > 1 {
        return Err(ERROR.into());
    }
    let mut original = xml.to_owned();
    if !text.is_empty() && !has_text {
        if let Some((i, x)) = empty {
            p.children[i].1 = x;
            original = p.join();
        }
    }
    patch_paragraph_texts(&original, text, false).ok_or_else(|| ERROR.to_owned())
}
fn patch_cell_content(
    xml: &str,
    changes: &Value,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let mut p = element_parts(xml, "w:tc")?;
    let mut indices = vec![];
    for (i, (name, _)) in p.children.iter().enumerate() {
        if name == "w:p" {
            indices.push(i)
        } else if !matches!(name.as_str(), "" | "w:tcPr") {
            return Err(
                "cannot replace paragraphs in a cell with nested tables or block-level controls"
                    .into(),
            );
        }
    }
    if let Some(text) = changes["text"].as_str() {
        if indices.len() != 1 {
            return Err(
                "cell text requires one paragraph. Use paras to replace the cell paragraphs".into(),
            );
        }
        let at = indices[0];
        p.children[at].1 = patch_cell_text(&p.children[at].1, text)?;
    } else {
        let paras = table_cell_paragraphs_xml(
            changes,
            changes["paras"]
                .as_array()
                .ok_or("invalid cell paragraphs")?,
            ctx,
        )?;
        if let Some(&first) = indices.first() {
            p.children[first].1 = paras;
            for i in indices.into_iter().skip(1).rev() {
                p.children.remove(i);
            }
        } else {
            p.children.push(("w:p".into(), paras))
        }
    }
    Ok(p.join())
}
fn patch_borders(xml: &str, tag: &str, spec: &JsonMap) -> Result<String, String> {
    let name = format!("w:{tag}");
    let mut p = element_parts(xml, &name)?;
    let props = border_model(&root(xml)?);
    for (side, v) in spec {
        let i = BORDER_SIDES
            .iter()
            .position(|s| *s == side)
            .ok_or("invalid border side")?;
        let mut old = props
            .get(side)
            .and_then(Value::as_object)
            .cloned()
            .unwrap_or_default();
        if let Some(new) = v.as_object() {
            old.extend(new.clone())
        }
        let raw = border_xml(
            tag,
            &[(side.clone(), Value::Object(old))].into_iter().collect(),
        )?;
        let mut fragment = raw[name.len() + 2..raw.len() - name.len() - 3].to_owned();
        let mut n = format!("w:{side}");
        let alias = match side.as_str() {
            "left" => Some("w:start"),
            "right" => Some("w:end"),
            _ => None,
        };
        if let Some(alias) = alias.filter(|k| p.get(k).is_some()) {
            p.children.retain(|(key, _)| key != &n);
            fragment = fragment.replacen(&format!("<{n} "), &format!("<{alias} "), 1);
            n = alias.to_owned()
        }
        let names = BORDER_SIDES[i + 1..]
            .iter()
            .map(|k| format!("w:{k}"))
            .collect::<Vec<_>>();
        let mut before = names.iter().map(String::as_str).collect::<Vec<_>>();
        before.extend(["w:end", "w:tl2br", "w:tr2bl"]);
        replace_child(&mut p.children, &n, fragment, &before);
    }
    Ok(p.join())
}
const TBL_ORDER: &[&str] = &[
    "w:tblStyle",
    "w:tblpPr",
    "w:tblOverlap",
    "w:bidiVisual",
    "w:tblStyleRowBandSize",
    "w:tblStyleColBandSize",
    "w:tblW",
    "w:jc",
    "w:tblCellSpacing",
    "w:tblInd",
    "w:tblBorders",
    "w:shd",
    "w:tblLayout",
    "w:tblCellMar",
    "w:tblLook",
    "w:tblCaption",
    "w:tblDescription",
    "w:tblPrChange",
];
const CELL_ORDER: &[&str] = &[
    "w:cnfStyle",
    "w:tcW",
    "w:gridSpan",
    "w:hMerge",
    "w:vMerge",
    "w:tcBorders",
    "w:shd",
    "w:noWrap",
    "w:tcMar",
    "w:textDirection",
    "w:tcFitText",
    "w:vAlign",
    "w:hideMark",
    "w:headers",
    "w:cellIns",
    "w:cellDel",
    "w:cellMerge",
    "w:tcPrChange",
];
const ROW_ORDER: &[&str] = &[
    "w:cnfStyle",
    "w:divId",
    "w:gridBefore",
    "w:gridAfter",
    "w:wBefore",
    "w:wAfter",
    "w:cantSplit",
    "w:trHeight",
    "w:tblHeader",
    "w:tblCellSpacing",
    "w:jc",
    "w:hidden",
    "w:ins",
    "w:del",
    "w:trPrChange",
];
fn resize(xml: &str, layout: &Value, available: i64) -> Result<String, String> {
    let n = root(xml)?;
    let cols = n
        .child("w:tblGrid")
        .into_iter()
        .flat_map(|g| g.named("w:gridCol"))
        .map(|c| c.num("w:w").unwrap_or(0))
        .collect::<Vec<_>>();
    if cols.is_empty() {
        return Err("table width changes require an explicit grid".into());
    }
    let mut model = n.child("w:tblPr").map(width_model).unwrap_or_default();
    model.retain(|k, _| matches!(k.as_str(), "width" | "layout"));
    if n.path("w:tblPr/w:tblW").and_then(|c| c.attr("w:type")) == Some("auto") {
        model.entry("layout").or_insert(json!("autoFit"));
    }
    model.extend(layout.as_object().ok_or("invalid table layout")?.clone());
    if (layout.get("colWidthsTwips").is_some() || layout["layout"] == "autoFit")
        && layout.get("width").is_none()
    {
        model.remove("width");
    }
    let (pref, mode, widths) = table_width_properties(&Value::Object(model), available, &cols)?;
    let x = patch_child(xml, "w:tbl", "w:tblPr", |props| {
        let mut p = element_parts(props, "w:tblPr")?;
        p.set("w:tblW", pref, TBL_ORDER);
        p.set("w:tblLayout", mode, TBL_ORDER);
        Ok(p.join())
    })?;
    let x = patch_child(&x, "w:tbl", "w:tblGrid", |g| {
        let mut p = element_parts(g, "w:tblGrid")?;
        let mut iter = widths.iter();
        for (name, part) in &mut p.children {
            if name == "w:gridCol" {
                *part = format!(
                    r#"<w:gridCol w:w="{}"/>"#,
                    iter.next().ok_or("inconsistent table grid")?
                )
            }
        }
        Ok(p.join())
    })?;
    map_children(&x, "w:tbl", "w:tr", &mut |row| {
        let mut i = root(row)?
            .path("w:trPr/w:gridBefore")
            .and_then(|n| n.num("w:val"))
            .unwrap_or(0)
            .max(0) as usize;
        map_children(row, "w:tr", "w:tc", &mut |cell| {
            let span = root(cell)?
                .path("w:tcPr/w:gridSpan")
                .and_then(|n| n.num("w:val"))
                .unwrap_or(1)
                .max(1) as usize;
            let width = widths
                .iter()
                .skip(i)
                .take(span)
                .try_fold(0i64, |acc, v| acc.checked_add(*v))
                .ok_or("invalid table width")?;
            i = i.saturating_add(span);
            patch_child(cell, "w:tc", "w:tcPr", |props| {
                let mut p = element_parts(props, "w:tcPr")?;
                p.set("w:tcW", table_width_xml("w:tcW", width), CELL_ORDER);
                Ok(p.join())
            })
        })
    })
}
fn patch_properties(xml: &str, l: &Value) -> Result<String, String> {
    let mut p = element_parts(xml, "w:tblPr")?;
    if let Some(n) = l["cellSpacing"].as_i64() {
        p.set(
            "w:tblCellSpacing",
            table_width_xml("w:tblCellSpacing", n),
            TBL_ORDER,
        )
    }
    if l["cellMargins"].is_object() {
        p.patch("w:tblCellMar", TBL_ORDER, |v| {
            patch_margins(v, "w:tblCellMar", &l["cellMargins"])
        })?
    }
    if let Some(s) = l["align"].as_str() {
        p.set(
            "w:jc",
            format!(r#"<w:jc w:val="{}"/>"#, attr(s)?),
            TBL_ORDER,
        )
    }
    let style = l["style"]
        .as_str()
        .map(|v| {
            let mut c = v.chars();
            format!(
                "Report{}{}",
                c.next()
                    .map(|s| s.to_uppercase().collect::<String>())
                    .unwrap_or_default(),
                c.as_str().to_lowercase()
            )
        })
        .or_else(|| l["styleId"].as_str().map(str::to_owned));
    if let Some(style) = &style {
        let grid = border_xml(
            "tblBorders",
            &BORDER_SIDES
                .iter()
                .map(|k| (k.to_string(), json!({})))
                .collect(),
        )?;
        p.children.retain(|(_, x)| *x != grid);
        p.set(
            "w:tblStyle",
            format!(r#"<w:tblStyle w:val="{}"/>"#, attr(style)?),
            TBL_ORDER,
        );
    }
    if style.is_some() || l["look"].is_object() {
        let mut look = p
            .get("w:tblLook")
            .map(root)
            .transpose()?
            .as_ref()
            .map(table_look_model)
            .unwrap_or_default();
        if let Some(o) = l["look"].as_object() {
            look.extend(o.clone())
        }
        p.set("w:tblLook", table_look_xml(&look), TBL_ORDER)
    }
    if let Some(spec) = l["borders"].as_object() {
        p.patch("w:tblBorders", TBL_ORDER, |x| {
            patch_borders(x, "tblBorders", spec)
        })?
    }
    Ok(p.join())
}
fn patch_cell(xml: &str, c: &Value, ctx: &mut RevisionContext) -> Result<String, String> {
    let mut x = if c.get("text").is_some() || c.get("paras").is_some() {
        patch_cell_content(xml, c, ctx)?
    } else {
        xml.to_owned()
    };
    if ["margins", "fill", "vAlign", "borders"]
        .iter()
        .any(|k| c.get(*k).is_some())
    {
        x = patch_child(&x, "w:tc", "w:tcPr", |props| {
            let mut p = element_parts(props, "w:tcPr")?;
            if c["margins"].is_object() {
                p.patch("w:tcMar", CELL_ORDER, |v| {
                    patch_margins(v, "w:tcMar", &c["margins"])
                })?
            }
            if let Some(spec) = c["borders"].as_object() {
                p.patch("w:tcBorders", CELL_ORDER, |x| {
                    patch_borders(x, "tcBorders", spec)
                })?
            }
            if c.get("fill").is_some() {
                p.set("w:shd", shading_xml(c["fill"].as_str())?, CELL_ORDER)
            }
            if let Some(s) = c["vAlign"].as_str() {
                p.set(
                    "w:vAlign",
                    format!(r#"<w:vAlign w:val="{}"/>"#, attr(s)?),
                    CELL_ORDER,
                )
            }
            Ok(p.join())
        })?
    }
    if let Some(f) = c["format"].as_object().filter(|_| c.get("paras").is_none()) {
        x = map_children(&x, "w:tc", "w:p", &mut |para| {
            patch_child(para, "w:p", "w:pPr", |props| {
                patch_paragraph_properties(props, f)
            })
        })?
    }
    Ok(x)
}
fn merge_settings(changes: &mut Value, layer: &Value) -> Result<(), String> {
    for (k, v) in layer.as_object().into_iter().flatten() {
        if k == "borders" {
            for (side, settings) in v.as_object().into_iter().flatten() {
                if changes[k][side].is_null() {
                    changes[k][side] = json!({})
                }
                let old = changes[k][side]
                    .as_object_mut()
                    .ok_or("invalid border settings")?;
                if let Some(new) = settings.as_object() {
                    old.extend(new.clone())
                }
            }
        } else if matches!(k.as_str(), "format" | "margins") && v.is_object() {
            if changes[k].is_null() {
                changes[k] = json!({})
            }
            let base = changes[k]
                .as_object_mut()
                .ok_or("invalid cell formatting")?;
            if k == "format" && v.get("lineSpacing").is_some() && v.get("lineRawTwips").is_none() {
                base.remove("lineRawTwips");
                base.remove("lineRule");
            }
            base.extend(v.as_object().unwrap().clone());
        } else {
            changes[k] = v.clone()
        }
    }
    Ok(())
}
pub(super) fn patch_table(
    xml: &str,
    layout: &Value,
    available_width: i64,
    ctx: &mut RevisionContext,
) -> Result<String, String> {
    let ops = layout["structure"]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default();
    let mut x = if ops.is_empty() {
        xml.to_owned()
    } else {
        reshape_table(xml, ops, ctx)?
    };
    if !ops.is_empty()
        || ["layout", "width", "colWidthsTwips", "colWidthsPct"]
            .iter()
            .any(|k| layout.get(*k).is_some())
    {
        x = resize(&x, layout, available_width)?;
    }
    if [
        "cellSpacing",
        "cellMargins",
        "align",
        "style",
        "styleId",
        "look",
        "borders",
    ]
    .iter()
    .any(|k| layout.get(*k).is_some())
    {
        x = patch_child(&x, "w:tbl", "w:tblPr", |p| patch_properties(p, layout))?
    }
    let mut pending = BTreeMap::new();
    for cell in layout["cells"].as_array().into_iter().flatten() {
        let row = cell["row"].as_u64().ok_or("invalid row")? as usize;
        let col = cell["column"].as_u64().ok_or("invalid column")? as usize;
        if pending.insert((row, col), cell).is_some() {
            return Err(format!(
                "combine changes for table cell at row {row}, column {col}"
            ));
        }
    }
    let props = &layout["rowProperties"];
    let rows = &layout["rowFormats"];
    let cols = &layout["columnFormats"];
    let headers = layout["headerRows"].as_u64().map(|n| n as usize);
    let mut unmatched = cols
        .as_object()
        .into_iter()
        .flat_map(|o| o.keys())
        .filter_map(|s| s.parse::<usize>().ok())
        .collect::<BTreeSet<_>>();
    if pending.is_empty()
        && headers.is_none()
        && unmatched.is_empty()
        && !rows.is_object()
        && !props.is_object()
    {
        return Ok(x);
    }
    let mut count = 0usize;
    let out = map_children(&x, "w:tbl", "w:tr", &mut |row| {
        let i = count;
        count += 1;
        let key = i.to_string();
        let mut spec = props[&key].as_object().cloned().unwrap_or_default();
        if let Some(n) = headers {
            spec.insert("repeatHeader".into(), json!(i < n));
        }
        let mut x = row.to_owned();
        if !spec.is_empty() {
            let mut r = element_parts(row, "w:tr")?;
            r.patch("w:trPr", &["w:trPr", "w:tc", "w:sdt"], |props| {
                let mut p = element_parts(props, "w:trPr")?;
                for (k, v) in row_properties_xml(&spec)? {
                    p.set(&k, v.as_str().unwrap_or("").into(), ROW_ORDER)
                }
                Ok(p.join())
            })?;
            x = r.join();
        }
        let mut next = 0;
        map_children(&x, "w:tr", "w:tc", &mut |cell| {
            if next > 0
                && root(cell)?
                    .path("w:tcPr/w:hMerge")
                    .is_some_and(|n| n.attr("w:val") != Some("restart"))
            {
                return Ok(cell.to_owned());
            }
            let j = next;
            next += 1;
            unmatched.remove(&j);
            let mut changes = json!({});
            for layer in [
                &cols[j.to_string()],
                &rows[&key],
                pending.remove(&(i, j)).unwrap_or(&Value::Null),
            ] {
                merge_settings(&mut changes, layer)?;
            }
            if changes == json!({}) {
                return Ok(cell.to_owned());
            }
            patch_cell(cell, &changes, ctx)
        })
    })?;
    if headers.is_some_and(|n| n > count)
        || [props, rows]
            .iter()
            .filter_map(|v| v.as_object())
            .flat_map(|o| o.keys())
            .any(|k| k.parse::<usize>().map_or(true, |n| n >= count))
    {
        return Err("table row properties reference a missing row".into());
    }
    if let Some(col) = unmatched.first() {
        return Err(format!(
            "table column format references missing cell position {col}"
        ));
    }
    if let Some((row, col)) = pending.keys().next() {
        return Err(format!("table cell not found: row {row}, column {col}"));
    }
    Ok(out)
}
