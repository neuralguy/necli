use base64::Engine;
use roxmltree::Node;
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::path::{Component, Path};

use crate::archive::{DocxArchive, REL_NS, W_NS};
const MATH_NS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/math";

fn is_math(node: Node<'_, '_>, name: &str) -> bool {
    node.is_element()
        && node.tag_name().namespace() == Some(MATH_NS)
        && node.tag_name().name() == name
}
use crate::xml::{self, attr, boolean, child, child_val, descendants, is_w, raw, text};

fn value_or_null(obj: &mut Map<String, Value>, key: &str, value: Option<Value>) {
    if let Some(value) = value {
        obj.insert(key.to_owned(), value);
    }
}

fn str_or_null(obj: &mut Map<String, Value>, key: &str, value: Option<&str>) {
    value_or_null(obj, key, value.map(|v| Value::String(v.to_owned())));
}

fn int_or_null(obj: &mut Map<String, Value>, key: &str, value: Option<&str>) {
    value_or_null(
        obj,
        key,
        value.and_then(|s| s.parse::<i64>().ok()).map(|x| json!(x)),
    );
}

fn rels(archive: &DocxArchive) -> HashMap<String, (String, bool)> {
    let mut map = HashMap::new();

    if let Some(xml) = archive.optional_xml("word/_rels/document.xml.rels") {
        if let Ok(doc) = xml::parse(&xml) {
            for node in doc
                .descendants()
                .filter(|n| n.is_element() && n.tag_name().name() == "Relationship")
            {
                if let (Some(id), Some(target)) = (node.attribute("Id"), node.attribute("Target")) {
                    map.insert(
                        id.to_owned(),
                        (
                            target.to_owned(),
                            node.attribute("TargetMode") == Some("External"),
                        ),
                    );
                }
            }
        }
    }

    map
}

fn part_path(target: &str) -> Option<String> {
    if target.starts_with('/') {
        return Some(target.trim_start_matches('/').to_owned());
    }

    let mut parts = vec!["word".to_string()];

    for component in Path::new(target).components() {
        match component {
            Component::Normal(seg) => parts.push(seg.to_string_lossy().into_owned()),
            Component::ParentDir => {
                if parts.pop().is_none() {
                    return None;
                }
            }
            Component::CurDir => {}
            _ => return None,
        }
    }

    Some(parts.join("/"))
}

fn paragraph_format(node: Node<'_, '_>) -> Option<Value> {
    let pp = child(node, "pPr")?;
    let mut fmt = Map::new();

    str_or_null(
        &mut fmt,
        "align",
        child_val(pp, "jc").map(|v| match v {
            "both" => "justify",
            "start" => "left",
            "end" => "right",
            other => other,
        }),
    );

    if let Some(spacing) = child(pp, "spacing") {
        int_or_null(&mut fmt, "spaceBefore", attr(spacing, "before"));
        int_or_null(&mut fmt, "spaceAfter", attr(spacing, "after"));

        if let Some(line) = attr(spacing, "line").and_then(|v| v.parse::<i64>().ok()) {
            fmt.insert("lineRawTwips".into(), json!(line));
            let rule = attr(spacing, "lineRule").unwrap_or("auto");
            fmt.insert("lineRule".into(), json!(rule));

            if rule == "auto" {
                fmt.insert(
                    "lineSpacing".into(),
                    json!(((line as f64 / 240.0) * 100.0).round() / 100.0),
                );
            }
        }
    }

    if let Some(ind) = child(pp, "ind") {
        int_or_null(
            &mut fmt,
            "indentLeft",
            attr(ind, "left").or_else(|| attr(ind, "start")),
        );
        int_or_null(
            &mut fmt,
            "indentRight",
            attr(ind, "right").or_else(|| attr(ind, "end")),
        );
        let first = attr(ind, "firstLine")
            .and_then(|v| v.parse::<i64>().ok())
            .or_else(|| {
                attr(ind, "hanging")
                    .and_then(|v| v.parse::<i64>().ok())
                    .map(|v| -v)
            });
        value_or_null(&mut fmt, "indentFirstLine", first.map(|v| json!(v)));
    }

    for (tag, key) in [
        ("pageBreakBefore", "pageBreakBefore"),
        ("keepNext", "keepNext"),
        ("keepLines", "keepLines"),
        ("contextualSpacing", "contextualSpacing"),
        ("bidi", "bidi"),
    ] {
        if boolean(pp, tag) {
            fmt.insert(key.to_string(), json!(true));
        }
    }

    if let Some(widow) = child(pp, "widowControl") {
        fmt.insert(
            "widowControl".into(),
            json!(!matches!(attr(widow, "val"), Some("0" | "false"))),
        );
    }

    if let Some(shd) = child(pp, "shd") {
        str_or_null(
            &mut fmt,
            "shadingFill",
            attr(shd, "fill").filter(|v| *v != "auto"),
        );
    }

    if let Some(borders) = child(pp, "pBdr") {
        let mut present = String::new();

        for (tag, letter) in [("top", 't'), ("bottom", 'b'), ("left", 'l'), ("right", 'r')] {
            if child(borders, tag).is_some_and(|n| attr(n, "val") != Some("none")) {
                present.push(letter);
            }
        }

        if !present.is_empty() {
            fmt.insert("borders".into(), json!(present));
        }
    }

    if let Some(tabs) = child(pp, "tabs") {
        let stops: Vec<Value> = tabs
            .children()
            .filter(|n| is_w(*n, "tab"))
            .filter_map(|n| {
                let pos = attr(n, "pos")?.parse::<i64>().ok()?;
                let mut stop = json!({"pos": pos, "val": attr(n, "val").unwrap_or("left")});

                if let Some(leader) = attr(n, "leader").filter(|v| *v != "none") {
                    stop["leader"] = json!(leader);
                }

                Some(stop)
            })
            .collect();

        if !stops.is_empty() {
            fmt.insert("tabStops".into(), json!(stops));
        }
    }

    if let Some(frame) = child(pp, "framePr") {
        if let Some(kind @ ("drop" | "margin")) = attr(frame, "dropCap") {
            fmt.insert("dropCap".into(), json!({"type": kind, "lines": attr(frame, "lines").and_then(|v| v.parse::<u32>().ok()).unwrap_or(3)}));
        }
    }

    if fmt.is_empty() {
        None
    } else {
        // The Python bridge serializes all boolean ParaFormat defaults once
        // any paragraph format property is present.
        for (tag, key) in [
            ("pageBreakBefore", "pageBreakBefore"),
            ("keepNext", "keepNext"),
            ("keepLines", "keepLines"),
            ("contextualSpacing", "contextualSpacing"),
            ("bidi", "bidi"),
        ] {
            fmt.entry(key).or_insert_with(|| json!(boolean(pp, tag)));
        }
        Some(Value::Object(fmt))
    }
}

fn run_value(run: Node<'_, '_>, document_xml: &str, link: Option<Value>) -> Option<Value> {
    if let Some(reference) = run
        .children()
        .find(|n| is_w(*n, "footnoteReference") || is_w(*n, "endnoteReference"))
    {
        let kind = if is_w(reference, "footnoteReference") {
            "footnote"
        } else {
            "endnote"
        };
        let id = attr(reference, "id")?;
        return Some(json!({"text": id, "noteRef": {"kind": kind, "id": id}}));
    }
    let mut visible = String::new();

    for item in run.children().filter(|n| n.is_element()) {
        if is_w(item, "t") || is_w(item, "delText") {
            visible.push_str(item.text().unwrap_or(""));
        } else if is_w(item, "tab") {
            visible.push('\t');
        } else if is_w(item, "br") {
            visible.push(if attr(item, "type") == Some("page") {
                '\u{000C}'
            } else {
                '\n'
            });
        } else if is_w(item, "cr") {
            visible.push('\n');
        } else if is_w(item, "noBreakHyphen") {
            visible.push('\u{2011}');
        } else if is_w(item, "sym") {
            if let Some(code) = attr(item, "char").and_then(|v| u32::from_str_radix(v, 16).ok()) {
                let font = attr(item, "font").unwrap_or("");
                let decoded = crate::symbols::decode_symbol_char(font, code)
                    .or_else(|| char::from_u32((code & 0xFF) + 0xF000));

                if let Some(decoded) = decoded {
                    visible.push(decoded);
                }
            }
        }
    }

    if visible.is_empty()
        && !run
            .descendants()
            .any(|n| is_w(n, "footnoteReference") || is_w(n, "endnoteReference"))
    {
        return None;
    }

    let mut out = Map::new();
    out.insert("text".to_owned(), json!(visible));

    if let Some(link) = link {
        out.insert("link".to_owned(), link);
    }

    if let Some(pr) = child(run, "rPr") {
        out.insert("rawRPr".to_owned(), json!(raw(document_xml, pr)));

        if let Some(style) = child_val(pr, "rStyle").filter(|v| *v != "Hyperlink") {
            out.insert("styleId".into(), json!(style));
        }

        for (tag, key) in [
            ("b", "bold"),
            ("i", "italic"),
            ("u", "underline"),
            ("strike", "strike"),
        ] {
            let enabled = if tag == "u" {
                child(pr, tag)
                    .is_some_and(|n| !matches!(attr(n, "val"), Some("none" | "0" | "false")))
            } else {
                boolean(pr, tag)
            };

            if enabled {
                out.insert(key.to_owned(), json!(true));
            }
        }

        str_or_null(
            &mut out,
            "color",
            child_val(pr, "color").filter(|v| *v != "auto"),
        );
        int_or_null(&mut out, "sizeHalfPoints", child_val(pr, "sz"));

        if let Some(font) = child(pr, "rFonts") {
            str_or_null(
                &mut out,
                "font",
                attr(font, "eastAsia")
                    .or_else(|| attr(font, "ascii"))
                    .or_else(|| attr(font, "hAnsi")),
            );
        }

        int_or_null(&mut out, "charSpacingTwips", child_val(pr, "spacing"));
        int_or_null(&mut out, "charScalePct", child_val(pr, "w"));
        str_or_null(
            &mut out,
            "highlight",
            child_val(pr, "highlight").filter(|v| *v != "none"),
        );
        str_or_null(&mut out, "vertAlign", child_val(pr, "vertAlign"));
        str_or_null(&mut out, "em", child_val(pr, "em"));
    }

    if let Some(font) = out
        .get("font")
        .and_then(Value::as_str)
        .map(ToOwned::to_owned)
    {
        if let Some(decoded) = crate::symbols::decode_symbol_text(&font, &visible) {
            out.insert("text".into(), json!(decoded));
            out.remove("font");

            if let Some(raw_props) = out.get("rawRPr").and_then(Value::as_str) {
                if let Ok(pattern) = regex::Regex::new(r"<w:rFonts\b[^>]*/>") {
                    let updated = pattern.replace_all(raw_props, "").to_string();
                    out.insert("rawRPr".into(), json!(updated));
                }
            }
        }
    }

    for (tag, key) in [("ins", "ins"), ("del", "del")] {
        if let Some(revision) = run.ancestors().find(|a| is_w(*a, tag)) {
            let mut rev = Map::new();
            str_or_null(&mut rev, "author", attr(revision, "author"));
            str_or_null(&mut rev, "date", attr(revision, "date"));
            str_or_null(&mut rev, "id", attr(revision, "id"));
            out.insert(key.into(), Value::Object(rev));
        }
    }

    if let Some(reference) = run
        .descendants()
        .find(|n| is_w(*n, "footnoteReference") || is_w(*n, "endnoteReference"))
    {
        let kind = if is_w(reference, "footnoteReference") {
            "footnote"
        } else {
            "endnote"
        };
        out.insert(
            "noteRef".into(),
            json!({"kind": kind, "id": attr(reference, "id").unwrap_or("")}),
        );
    }

    Some(Value::Object(out))
}

fn paragraph_runs(
    node: Node<'_, '_>,
    source: &str,
    relationships: &HashMap<String, (String, bool)>,
) -> Vec<Value> {
    let mut runs = Vec::new();
    let mut active = std::collections::BTreeSet::new();

    for item in node.descendants() {
        if is_w(item, "commentRangeStart") {
            if let Some(id) = attr(item, "id") {
                active.insert(id.to_owned());
            }
            continue;
        }

        if is_w(item, "commentRangeEnd") {
            if let Some(id) = attr(item, "id") {
                active.remove(id);
            }
            continue;
        }

        if is_math(item, "oMath") {
            let visible = item
                .descendants()
                .filter(|node| is_math(*node, "t"))
                .filter_map(|node| node.text())
                .collect::<String>();
            if !visible.is_empty() {
                runs.push(json!({"text": visible, "math": {"omml": raw(source, item)}}));
            }
            continue;
        }

        if !is_w(item, "r") {
            continue;
        }

        let link = item
            .ancestors()
            .find(|p| is_w(*p, "hyperlink"))
            .and_then(|hyperlink| {
                if let Some(anchor) = attr(hyperlink, "anchor") {
                    return Some(json!({"href": format!("#{anchor}")}));
                }

                let id = hyperlink.attribute((REL_NS, "id"))?;
                let (target, _) = relationships.get(id)?;
                Some(json!({"href": target, "rId": id}))
            });

        if let Some(mut value) = run_value(item, source, link) {
            if !active.is_empty() {
                value["commentIds"] = json!(active.iter().collect::<Vec<_>>());
            }

            let mergeable = |run: &Value| {
                run["ins"].is_null()
                    && run["del"].is_null()
                    && run["math"].is_null()
                    && run["ruby"].is_null()
                    && run["noteRef"].is_null()
                    && run["refField"].is_null()
                    && run["instrField"].is_null()
                    && run["xeTerm"].is_null()
            };

            let mut merged = false;

            if let Some(previous) = runs.last_mut() {
                if mergeable(previous) && mergeable(&value) {
                    let mut old_style = previous.clone();
                    let mut new_style = value.clone();
                    old_style
                        .as_object_mut()
                        .map(|object| object.remove("text"));
                    new_style
                        .as_object_mut()
                        .map(|object| object.remove("text"));

                    if old_style == new_style {
                        let appended = value["text"].as_str().unwrap_or("").to_owned();
                        let existing = previous["text"].as_str().unwrap_or("").to_owned();
                        previous["text"] = json!(existing + &appended);
                        merged = true;
                    }
                }
            }

            if !merged {
                runs.push(value);
            }
        }
    }

    runs
}

fn through_sdt<'a, 'input>(node: Node<'a, 'input>, name: &str) -> Vec<Node<'a, 'input>> {
    let mut result = Vec::new();
    for child_node in node.children().filter(|n| n.is_element()) {
        if is_w(child_node, name) {
            result.push(child_node);
        } else if is_w(child_node, "sdt") {
            if let Some(content) = child(child_node, "sdtContent") {
                result.extend(content.children().filter(|n| is_w(*n, name)));
            }
        }
    }
    result
}

fn table(node: Node<'_, '_>) -> Value {
    let mut rows = Vec::new();

    for tr in through_sdt(node, "tr") {
        let mut cells = Vec::<Value>::new();

        for tc in through_sdt(tr, "tc") {
            let mut cell = Map::new();
            let mut paragraphs = Vec::new();

            for paragraph in through_sdt(tc, "p") {
                paragraphs.push(text(paragraph));
                if !cell.contains_key("align") {
                    if let Some(jc) = child(paragraph, "pPr").and_then(|pr| child_val(pr, "jc")) {
                        let align = match jc {
                            "both" => Some("justify"),
                            "start" => Some("left"),
                            "end" => Some("right"),
                            "left" | "right" | "center" => Some(jc),
                            _ => None,
                        };
                        if let Some(align) = align {
                            cell.insert("align".into(), json!(align));
                        }
                    }
                }
            }
            while paragraphs.len() > 1 && paragraphs.last().is_some_and(String::is_empty) {
                paragraphs.pop();
            }
            cell.insert("paras".into(), json!(paragraphs));

            if let Some(pr) = child(tc, "tcPr") {
                if let Some(span) = child_val(pr, "gridSpan").and_then(|s| s.parse::<u64>().ok()) {
                    if span > 1 {
                        cell.insert("colSpan".into(), json!(span));
                    }
                }

                for name in ["vMerge", "hMerge"] {
                    if let Some(property) = child(pr, name) {
                        cell.insert(
                            name.into(),
                            json!(if attr(property, "val") == Some("restart") {
                                "restart"
                            } else {
                                "continue"
                            }),
                        );
                    }
                }

                str_or_null(
                    &mut cell,
                    "fill",
                    child(pr, "shd")
                        .and_then(|n| attr(n, "fill"))
                        .filter(|v| *v != "auto"),
                );
                str_or_null(
                    &mut cell,
                    "vAlign",
                    child_val(pr, "vAlign").filter(|v| matches!(*v, "top" | "center" | "bottom")),
                );
            }

            if cell.get("hMerge").and_then(Value::as_str) == Some("continue") {
                if let Some(previous) = cells.last_mut() {
                    let old = previous["colSpan"].as_u64().unwrap_or(1);
                    let span = cell.get("colSpan").and_then(Value::as_u64).unwrap_or(1);
                    previous["colSpan"] = json!(old + span);
                    continue;
                }
            }

            cells.push(Value::Object(cell));
        }

        if !cells.is_empty() {
            rows.push(json!(cells));
        }
    }

    let mut model = json!({"rows":rows});
    if let Some(grid) = child(node, "tblGrid") {
        let widths: Vec<f64> = grid
            .children()
            .filter(|n| is_w(*n, "gridCol"))
            .map(|n| {
                attr(n, "w")
                    .and_then(|v| v.parse::<f64>().ok())
                    .unwrap_or(0.0)
            })
            .collect();
        let sum: f64 = widths.iter().sum();
        if sum > 0.0 {
            model["colWidthsPct"] =
                json!(widths.iter().map(|w| w / sum * 100.0).collect::<Vec<_>>());
        }
    }
    model
}

fn styles(archive: &DocxArchive) -> (Vec<Value>, HashMap<String, usize>, Option<Value>) {
    let mut list = Vec::new();
    let mut headings = HashMap::new();
    let mut defaults = None;

    if let Some(xml) = archive.optional_xml("word/styles.xml") {
        if let Ok(doc) = xml::parse(&xml) {
            for n in descendants(doc.root_element(), "style") {
                let Some(style_id) = attr(n, "styleId") else {
                    continue;
                };
                let name = child_val(n, "name").unwrap_or(style_id);
                let kind = attr(n, "type").unwrap_or("paragraph");
                let heading = if kind == "paragraph" {
                    let suffix = style_id
                        .strip_prefix("Heading")
                        .or_else(|| name.strip_prefix("heading "));
                    suffix
                        .and_then(|v| v.parse::<usize>().ok())
                        .filter(|v| (1..=9).contains(v))
                        .or_else(|| {
                            child(n, "pPr")
                                .and_then(|pr| child_val(pr, "outlineLvl"))
                                .and_then(|v| v.parse::<usize>().ok())
                                .filter(|v| *v <= 8)
                                .map(|v| v + 1)
                        })
                } else {
                    None
                };
                let mut info = json!({"styleId": style_id, "name": name, "type": kind, "headingLevel": heading});

                if boolean(n, "semiHidden") {
                    info["semiHidden"] = json!(true);
                }

                if boolean(n, "qFormat") {
                    info["qFormat"] = json!(true);
                }

                if let Some(level) = heading {
                    headings.insert(style_id.to_owned(), level);
                }

                if !info["semiHidden"].as_bool().unwrap_or(false) {
                    list.push(info);
                }
            }

            if let Some(dd) = descendants(doc.root_element(), "docDefaults").next() {
                let mut data = Map::new();

                if let Some(rpr) = descendants(dd, "rPr").next() {
                    if let Some(sz) = child_val(rpr, "sz").and_then(|v| v.parse::<i64>().ok()) {
                        data.insert("sizeHalfPoints".into(), json!(sz));
                    }

                    if let Some(fonts) = child(rpr, "rFonts") {
                        str_or_null(&mut data, "asciiFont", attr(fonts, "ascii"));
                        str_or_null(&mut data, "eastAsiaFont", attr(fonts, "eastAsia"));
                    }
                }

                if let Some(ppr) = descendants(dd, "pPr").next() {
                    if let Some(spacing) = child(ppr, "spacing") {
                        int_or_null(&mut data, "lineRawTwips", attr(spacing, "line"));
                        str_or_null(&mut data, "lineRule", attr(spacing, "lineRule"));
                        if let Some(line) =
                            attr(spacing, "line").and_then(|v| v.parse::<f64>().ok())
                        {
                            if line > 0.0 && attr(spacing, "lineRule").unwrap_or("auto") == "auto" {
                                data.insert(
                                    "lineSpacing".into(),
                                    json!(((line / 240.0) * 100.0).round() / 100.0),
                                );
                            }
                        }
                        int_or_null(&mut data, "spaceAfterTwips", attr(spacing, "after"));
                        int_or_null(&mut data, "spaceBeforeTwips", attr(spacing, "before"));
                    }
                }

                if !data.is_empty() {
                    defaults = Some(Value::Object(data));
                }
            }
        }
    }

    (list, headings, defaults)
}

fn numbering(archive: &DocxArchive) -> (Value, HashMap<String, String>) {
    let mut definitions = Map::new();
    let mut kinds = HashMap::new();

    if let Some(xml) = archive.optional_xml("word/numbering.xml") {
        if let Ok(doc) = xml::parse(&xml) {
            let root = doc.root_element();
            let mut abstracts = HashMap::new();

            for a in root.children().filter(|n| is_w(*n, "abstractNum")) {
                let Some(id) = attr(a, "abstractNumId") else {
                    continue;
                };
                let mut levels = Map::new();

                for level in a.children().filter(|n| is_w(*n, "lvl")) {
                    let Some(index) = attr(level, "ilvl") else {
                        continue;
                    };
                    levels.insert(index.to_string(), json!({
                        "numFmt": child_val(level, "numFmt").unwrap_or("decimal"),
                        "lvlText": child_val(level, "lvlText").unwrap_or(""),
                        "start": child_val(level, "start").and_then(|v| v.parse::<i64>().ok()).unwrap_or(1),
                    }));
                }

                abstracts.insert(id.to_owned(), Value::Object(levels));
            }

            for num in root.children().filter(|n| is_w(*n, "num")) {
                let (Some(id), Some(abs)) = (attr(num, "numId"), child_val(num, "abstractNumId"))
                else {
                    continue;
                };
                let levels = abstracts.get(abs).cloned().unwrap_or_else(|| json!({}));
                let mut overrides = Map::new();

                for over in num.children().filter(|n| is_w(*n, "lvlOverride")) {
                    if let Some(index) = attr(over, "ilvl") {
                        if let Some(start) =
                            child_val(over, "startOverride").and_then(|v| v.parse::<i64>().ok())
                        {
                            overrides.insert(index.into(), json!(start));
                        }
                    }
                }

                let kind = if levels["0"]["numFmt"] == "bullet" {
                    "bullet"
                } else {
                    "ordered"
                };
                kinds.insert(id.to_owned(), kind.to_owned());
                definitions.insert(
                    id.into(),
                    json!({
                        "numId": id,
                        "abstractNumId": abs,
                        "levels": levels,
                        "startOverrides": overrides
                    }),
                );
            }
        }
    }

    (Value::Object(definitions), kinds)
}

fn note_part(archive: &DocxArchive, kind: &str) -> Vec<Value> {
    let path = format!("word/{kind}s.xml");
    let mut result = Vec::new();

    if let Some(xml) = archive.optional_xml(&path) {
        if let Ok(doc) = xml::parse(&xml) {
            for node in doc.root_element().children().filter(|n| is_w(*n, kind)) {
                let Some(id) = attr(node, "id") else { continue };

                if id.parse::<i64>().ok().is_some_and(|value| value <= 0)
                    || attr(node, "type").is_some()
                {
                    continue;
                }

                let mut paragraphs: Vec<String> = descendants(node, "p").map(text).collect();

                if let Some(first) = paragraphs.first_mut() {
                    *first = first.trim_start_matches(char::is_whitespace).to_owned();
                }

                result.push(json!({"id": id, "text": paragraphs.join("\n")}));
            }
        }
    }

    result
}

fn comments(archive: &DocxArchive) -> Vec<Value> {
    let mut out = Vec::new();
    let mut paragraph_indices = HashMap::new();

    if let Some(xml) = archive.optional_xml("word/comments.xml") {
        if let Ok(doc) = xml::parse(&xml) {
            for n in descendants(doc.root_element(), "comment") {
                let Some(id) = attr(n, "id") else { continue };
                let paragraphs: Vec<_> = descendants(n, "p").collect();
                let mut value = json!({
                    "id": id,
                    "author": attr(n, "author").unwrap_or(""),
                    "text": paragraphs.iter().map(|p| text(*p)).collect::<Vec<_>>().join("\n"),
                    "done": false
                });

                if let Some(initials) = attr(n, "initials") {
                    value["initials"] = json!(initials);
                }

                if let Some(date) = attr(n, "date") {
                    value["date"] = json!(date);
                }

                if let Some(para_id) = paragraphs.last().and_then(|p| {
                    p.attribute((
                        "http://schemas.microsoft.com/office/word/2010/wordml",
                        "paraId",
                    ))
                }) {
                    paragraph_indices.insert(para_id.to_owned(), out.len());
                    value["paraId"] = json!(para_id);
                }

                out.push(value);
            }
        }
    }

    if let Some(xml) = archive.optional_xml("word/commentsExtended.xml") {
        if let Ok(doc) = xml::parse(&xml) {
            let namespace = "http://schemas.microsoft.com/office/word/2012/wordml";

            for item in doc
                .descendants()
                .filter(|n| n.is_element() && n.tag_name().name() == "commentEx")
            {
                let Some(para_id) = item.attribute((namespace, "paraId")) else {
                    continue;
                };
                let Some(index) = paragraph_indices.get(para_id) else {
                    continue;
                };
                out[*index]["done"] = json!(matches!(
                    item.attribute((namespace, "done")),
                    Some("1" | "true")
                ));

                if let Some(parent) = item.attribute((namespace, "paraIdParent")) {
                    if let Some(parent_index) = paragraph_indices.get(parent) {
                        let id = out[*parent_index]["id"].clone();
                        out[*index]["parentId"] = id;
                    }
                }
            }
        }
    }

    out
}

fn part_text(
    archive: &DocxArchive,
    links: &HashMap<String, (String, bool)>,
    doc: &roxmltree::Document<'_>,
    kind: &str,
) -> Option<(String, bool)> {
    let reference_name = format!("{kind}Reference");
    let reference = descendants(doc.root_element(), &reference_name)
        .find(|n| attr(*n, "type").map_or(true, |t| t == "default"))?;
    let rid = reference.attribute((REL_NS, "id"))?;
    let (target, external) = links.get(rid)?;

    if *external {
        return None;
    }

    let name = part_path(target)?;
    let source = archive.optional_xml(&name)?;
    let document = xml::parse(&source).ok()?;
    let mut lines = Vec::new();
    let mut contains_page_field = false;

    for paragraph in descendants(document.root_element(), "p") {
        if paragraph.descendants().any(|n| {
            n.is_element()
                && n.tag_name().name() == "shape"
                && n.attribute("id") == Some("PowerPlusWaterMarkObject1")
        }) {
            continue;
        }

        let mut content = String::new();
        let mut inside_cached_result = false;

        for element in paragraph.descendants().filter(|n| n.is_element()) {
            if is_w(element, "fldChar") {
                match attr(element, "fldCharType") {
                    Some("separate") => inside_cached_result = true,
                    Some("end") => inside_cached_result = false,
                    _ => {}
                }
            } else if is_w(element, "instrText") {
                let instr = element.text().unwrap_or("").trim().to_ascii_uppercase();

                if instr == "PAGE" || instr.starts_with("PAGE ") {
                    content.push('#');
                    contains_page_field = true;
                } else if instr == "NUMPAGES" || instr.starts_with("NUMPAGES ") {
                    content.push('\u{e000}');
                }
            } else if !inside_cached_result && is_w(element, "t") {
                content.push_str(element.text().unwrap_or(""));
            } else if !inside_cached_result && is_w(element, "tab") {
                content.push('\t');
            } else if !inside_cached_result && is_w(element, "br") {
                content.push('\n');
            }
        }

        lines.push(content);
    }

    Some((lines.join("\n"), contains_page_field))
}

fn watermark_text(archive: &DocxArchive) -> Option<String> {
    for (path, bytes) in &archive.entries {
        if !path.starts_with("word/header") || !path.ends_with(".xml") {
            continue;
        }

        let source = std::str::from_utf8(bytes).ok()?;
        let doc = xml::parse(source).ok()?;

        for shape in doc
            .descendants()
            .filter(|n| n.is_element() && n.tag_name().name() == "shape")
        {
            if shape.attribute("id") != Some("PowerPlusWaterMarkObject1") {
                continue;
            }

            if let Some(value) = shape
                .descendants()
                .find(|n| n.is_element() && n.tag_name().name() == "textpath")
                .and_then(|n| n.attribute("string"))
            {
                return Some(value.to_owned());
            }
        }
    }

    None
}

fn metadata_theme(archive: &DocxArchive) -> (Option<Value>, Option<Value>) {
    let Some(xml) = archive.optional_xml("word/theme/theme1.xml") else {
        return (None, None);
    };
    let Ok(doc) = xml::parse(&xml) else {
        return (None, None);
    };
    let mut fonts = Map::new();
    let mut colors = Map::new();

    for node in doc.descendants().filter(|n| n.is_element()) {
        match node.tag_name().name() {
            "majorFont" | "minorFont" => {
                let name = if node.tag_name().name() == "majorFont" {
                    "major"
                } else {
                    "minor"
                };
                if let Some(font) = node
                    .descendants()
                    .find(|n| n.is_element() && n.tag_name().name() == "latin")
                    .and_then(|n| n.attribute("typeface"))
                {
                    fonts.insert(name.into(), json!(font));
                }

                if name == "minor" {
                    if let Some(east_asia) = node
                        .children()
                        .find(|n| n.is_element() && n.tag_name().name() == "ea")
                        .and_then(|n| n.attribute("typeface"))
                        .filter(|s| !s.is_empty())
                    {
                        fonts.insert("eastAsia".into(), json!(east_asia));
                    }
                }
            }
            "clrScheme" => {
                if let Some(name) = node.attribute("name") {
                    colors.insert("name".into(), json!(name));
                }
                for c in node.children().filter(|n| n.is_element()) {
                    if let Some(hex) = c
                        .children()
                        .find(|n| n.is_element())
                        .and_then(|n| n.attribute("lastClr").or_else(|| n.attribute("val")))
                    {
                        colors.insert(c.tag_name().name().into(), json!(hex));
                    }
                }
            }
            _ => {}
        }
    }

    (
        if fonts.is_empty() {
            None
        } else {
            Some(Value::Object(fonts))
        },
        if colors.is_empty() {
            None
        } else {
            Some(Value::Object(colors))
        },
    )
}

fn paragraph_block(
    node: Node<'_, '_>,
    xml: &str,
    index: usize,
    headings: &HashMap<String, usize>,
    kinds: &HashMap<String, String>,
    links: &HashMap<String, (String, bool)>,
    archive: &DocxArchive,
) -> Value {
    let contents = raw(xml, node);
    let mut block = json!({"id": format!("b{index}"), "type": "paragraph", "docxIndex": index, "originalXml": contents, "hidden": false, "decorative": false});

    if child(node, "pPr")
        .and_then(|pr| child(pr, "sectPr"))
        .is_some()
    {
        block["type"] = json!("passthrough");
        block["label"] = json!("Section break paragraph");
        block["previewText"] = json!(text(node));
        return block;
    }

    if let Some(chart) = node
        .descendants()
        .find(|n| n.is_element() && n.tag_name().name() == "chart")
    {
        block["type"] = json!("passthrough");
        block["label"] = json!("Chart");
        block["previewText"] = json!("");
        if let Some(rid) = chart.attribute((REL_NS, "id")) {
            if let Some((target, false)) = links.get(rid).map(|(s, external)| (s, *external)) {
                if let Some(path) = part_path(target) {
                    if let Some(source) = archive.optional_xml(&path) {
                        if let Some(display) = crate::chart::parse_chart(&source, &path) {
                            block["chartDisplay"] = display;
                        }
                    }
                }
            }
        }
        return block;
    }

    if let Some(image) = node.descendants().find(|n| {
        if !n.is_element() || n.tag_name().name() != "blip" {
            return false;
        }

        !n.ancestors().any(|parent| {
            parent.is_element()
                && parent.tag_name().name() == "anchor"
                && parent.descendants().any(|shape| {
                    shape.is_element()
                        && shape.tag_name().name() == "docPr"
                        && shape
                            .attribute("name")
                            .is_some_and(|name| name.starts_with("necli-ink "))
                })
        })
    }) {
        if let Some(id) = image.attribute((REL_NS, "embed")) {
            if let Some((target, false)) = links.get(id).map(|(s, b)| (s, *b)) {
                if let Some(path) = part_path(target) {
                    if let Some(bytes) = archive.entries.get(&path) {
                        let mime = match path.rsplit('.').next().unwrap_or("") {
                            "png" => "image/png",
                            "jpg" | "jpeg" => "image/jpeg",
                            "tif" | "tiff" => "image/tiff",
                            "emf" => "image/emf",
                            "wmf" => "image/wmf",
                            "gif" => "image/gif",
                            "svg" => "image/svg+xml",
                            "webp" => "image/webp",
                            "bmp" => "image/bmp",
                            _ => "application/octet-stream",
                        };
                        block["type"] = json!("image");
                        block["label"] = json!("Image");
                        if let Some(align) = child(node, "pPr").and_then(|p| child_val(p, "jc")) {
                            if align == "center" || align == "right" || align == "end" {
                                block["imageAlign"] =
                                    json!(if align == "end" { "right" } else { align });
                            }
                        }
                        if let Some(anchor) = image
                            .ancestors()
                            .find(|p| p.is_element() && p.tag_name().name() == "anchor")
                        {
                            let wrap = if anchor.attribute("behindDoc") == Some("1") {
                                "behind".to_string()
                            } else if anchor.descendants().any(|n| {
                                n.is_element() && n.tag_name().name() == "wrapTopAndBottom"
                            }) {
                                "topBottom".to_string()
                            } else if let Some(shape) = anchor.descendants().find(|n| {
                                n.is_element()
                                    && matches!(
                                        n.tag_name().name(),
                                        "wrapSquare" | "wrapTight" | "wrapThrough"
                                    )
                            }) {
                                let prefix = match shape.tag_name().name() {
                                    "wrapTight" => "tight",
                                    "wrapThrough" => "through",
                                    _ => "square",
                                };
                                let side = anchor
                                    .descendants()
                                    .find(|n| n.is_element() && n.tag_name().name() == "positionH")
                                    .and_then(|n| {
                                        n.descendants().find(|n| {
                                            n.is_element() && n.tag_name().name() == "align"
                                        })
                                    })
                                    .and_then(|n| n.text())
                                    .filter(|text| matches!(*text, "left" | "right"))
                                    .unwrap_or("left");
                                format!("{prefix}-{side}")
                            } else {
                                "front".to_string()
                            };
                            block["imageWrap"] = json!(wrap);
                        }
                        block["imageDataUrl"] = json!(format!(
                            "data:{mime};base64,{}",
                            base64::engine::general_purpose::STANDARD.encode(bytes)
                        ));

                        if let Some(extent) = node
                            .descendants()
                            .find(|n| n.is_element() && n.tag_name().name() == "extent")
                        {
                            if let Some(cx) =
                                extent.attribute("cx").and_then(|v| v.parse::<f64>().ok())
                            {
                                block["imageWidthPx"] = json!((cx / 9525.0).round() as i64);
                            }

                            if let Some(cy) =
                                extent.attribute("cy").and_then(|v| v.parse::<f64>().ok())
                            {
                                block["imageHeightPx"] = json!((cy / 9525.0).round() as i64);
                            }
                        }

                        return block;
                    }
                }
            }
        }
    }

    if node
        .descendants()
        .any(|n| is_w(n, "fldChar") || is_w(n, "fldSimple") || is_w(n, "instrText"))
    {
        block["type"] = json!("passthrough");
        block["label"] = json!("Field");
        block["previewText"] = json!(text(node));
        block["fieldDisplay"] = json!({"text": text(node)});
        return block;
    }

    let math_nodes: Vec<_> = node
        .descendants()
        .filter(|n| is_math(*n, "oMath"))
        .collect();
    let math_is_standalone = node.descendants().any(|n| is_math(n, "oMathPara"))
        || !node
            .descendants()
            .any(|n| is_w(n, "t") && n.text().is_some_and(|t| !t.trim().is_empty()));
    if !math_nodes.is_empty() && math_is_standalone {
        block["type"] = json!("passthrough");
        block["label"] = json!("Equation");
        let tokens: Vec<String> = math_nodes
            .iter()
            .flat_map(|math| math.descendants())
            .filter(|n| is_math(*n, "t"))
            .filter_map(|n| n.text().map(ToOwned::to_owned))
            .collect();
        let omml = math_nodes
            .iter()
            .map(|math| raw(xml, *math))
            .collect::<String>();
        let mathml = crate::mathml::omml_to_mathml(&omml).unwrap_or_default();
        block["previewText"] = json!(tokens.join(""));
        let mut display = json!({"tokens": tokens});
        if !omml.is_empty() {
            display["omml"] = json!(omml);
        }
        if !mathml.is_empty() {
            display["mathml"] = json!(mathml);
        }
        block["formulaDisplay"] = display;
        return block;
    }

    if node
        .descendants()
        .any(|n| is_w(n, "object") || is_w(n, "pict"))
    {
        block["type"] = json!("passthrough");
        block["label"] = json!("Embedded object");
        block["previewText"] = json!(text(node));
        return block;
    }

    if let Some(pr) = child(node, "pPr") {
        if let Some(style) = child_val(pr, "pStyle") {
            block["styleId"] = json!(style);

            if let Some(level) = headings.get(style) {
                block["type"] = json!("heading");
                block["level"] = json!(level);
            }
        }

        if let Some(num_pr) = child(pr, "numPr") {
            if let Some(num_id) = child_val(num_pr, "numId") {
                block["type"] = json!("listItem");
                block["list"] = json!({
                    "kind": kinds.get(num_id).map(String::as_str).unwrap_or("bullet"),
                    "numId": num_id,
                    "ilvl": child_val(num_pr, "ilvl").and_then(|v| v.parse::<usize>().ok()).unwrap_or(0)
                });
            }
        }

        block["rawPPr"] = json!(raw(xml, pr));
    }

    if let Some(format) = paragraph_format(node) {
        block["format"] = format;
    }

    let runs = paragraph_runs(node, xml, links);
    block["text"] = json!(runs
        .iter()
        .filter_map(|r| r["text"].as_str())
        .collect::<Vec<_>>()
        .join(""));
    block["runs"] = json!(runs);

    let bookmarks: Vec<&str> = descendants(node, "bookmarkStart")
        .filter_map(|n| attr(n, "name"))
        .collect();

    if !bookmarks.is_empty() {
        block["bookmarks"] = json!(bookmarks);
    }

    let starts: Vec<&str> = descendants(node, "commentRangeStart")
        .filter_map(|n| attr(n, "id"))
        .collect();
    let ends: Vec<&str> = descendants(node, "commentRangeEnd")
        .filter_map(|n| attr(n, "id"))
        .collect();

    // Complete comment ranges are represented by run.commentIds. Only
    // ranges crossing paragraph boundaries belong to block-level markers.
    let crossing_starts: Vec<&str> = starts
        .iter()
        .copied()
        .filter(|id| !ends.contains(id))
        .collect();
    let crossing_ends: Vec<&str> = ends
        .iter()
        .copied()
        .filter(|id| !starts.contains(id))
        .collect();

    if !crossing_starts.is_empty() {
        block["commentStarts"] = json!(crossing_starts);
    }

    if !crossing_ends.is_empty() {
        block["commentEnds"] = json!(crossing_ends);
    }

    block
}

pub fn parse_document(archive: &DocxArchive) -> Result<Value, String> {
    let source = archive.xml("word/document.xml")?;
    let document = xml::parse(&source)?;
    let body = descendants(document.root_element(), "body")
        .next()
        .ok_or("missing w:body")?;
    let (style_list, headings, defaults) = styles(archive);
    let (numbering, kinds) = numbering(archive);
    let links = rels(archive);
    let mut blocks = Vec::new();
    let mut inks = Vec::new();

    for (index, node) in body.children().filter(|n| n.is_element()).enumerate() {
        for mut ink in crate::ink::find_inks(node, archive) {
            ink["anchorIndex"] = json!(index);
            inks.push(ink);
        }
        let kind = node.tag_name().name();
        let block = if is_w(node, "p") {
            paragraph_block(node, &source, index, &headings, &kinds, &links, archive)
        } else if is_w(node, "sdt") {
            if let Some(content) = child(node, "sdtContent") {
                if let Some(paragraph) = content.descendants().find(|part| is_w(*part, "p")) {
                    let mut block = paragraph_block(
                        paragraph, &source, index, &headings, &kinds, &links, archive,
                    );
                    let properties = child(node, "sdtPr");
                    let value = |name| {
                        properties
                            .and_then(|properties| descendants(properties, name).next())
                            .and_then(|item| attr(item, "val"))
                    };
                    let alias = value("alias").unwrap_or("");
                    let tag = value("tag").unwrap_or("");
                    let control_type = if properties
                        .is_some_and(|properties| descendants(properties, "date").next().is_some())
                    {
                        "date"
                    } else if properties.is_some_and(|properties| {
                        descendants(properties, "dropDownList").next().is_some()
                            || descendants(properties, "comboBox").next().is_some()
                    }) {
                        "dropdown"
                    } else if properties.is_some_and(|properties| {
                        descendants(properties, "checkbox").next().is_some()
                    }) {
                        "checkbox"
                    } else {
                        "text"
                    };

                    block["sdtShell"] = json!({
                        "alias": alias,
                        "tag": tag,
                        "controlType": control_type,
                        "openXml": &source[node.range().start..paragraph.range().start],
                        "closeXml": &source[paragraph.range().end..node.range().end]
                    });
                    block["originalXml"] = json!(raw(&source, node));

                    if block["label"].is_null() {
                        block["label"] = json!(if !alias.is_empty() {
                            alias
                        } else if !tag.is_empty() {
                            tag
                        } else {
                            "Content control"
                        });
                    }

                    block
                } else {
                    json!({"id":format!("b{index}"),"type":"passthrough","docxIndex":index,"hidden":false,
                        "decorative":false,"label":"Content control","originalXml":raw(&source,node)})
                }
            } else {
                json!({"id":format!("b{index}"),"type":"passthrough","docxIndex":index,"hidden":false,
                    "decorative":false,"label":"Content control","originalXml":raw(&source,node)})
            }
        } else if is_w(node, "tbl") {
            let table = table(node);
            // The legacy label counts raw XML rows, including nested tables.
            // The editable model deliberately contains only top-level rows.
            let count = descendants(node, "tr").count();
            let cols = descendants(node, "tr")
                .next()
                .map(|row| descendants(row, "tc").count())
                .unwrap_or(0);
            json!({
                "id": format!("b{index}"), "type": "table", "docxIndex": index,
                "originalXml": raw(&source, node), "hidden": false, "decorative": false,
                "label": format!("Table {count}×{cols}"), "previewText": text(node), "table": table
            })
        } else {
            json!({
                "id": format!("b{index}"), "type": "passthrough", "docxIndex": index,
                "originalXml": raw(&source, node), "hidden": is_w(node, "sectPr"),
                "decorative": false, "label": if is_w(node, "sectPr") { "Section properties" } else { kind }
            })
        };

        blocks.push(block);
    }

    let (theme_fonts, theme_colors) = metadata_theme(archive);
    let header_data = part_text(archive, &links, &document, "header");
    let footer_data = part_text(archive, &links, &document, "footer");
    let header = header_data.as_ref().map(|value| value.0.clone());
    let footer = footer_data.as_ref().map(|value| value.0.clone());
    let settings = archive.optional_xml("word/settings.xml");
    let mut protection = Value::Null;
    let mut even_odd = false;

    if let Some(settings_xml) = settings {
        if let Ok(settings_doc) = xml::parse(&settings_xml) {
            even_odd = boolean(settings_doc.root_element(), "evenAndOddHeaders");

            if let Some(p) = descendants(settings_doc.root_element(), "documentProtection").next() {
                if let Some(edit) = attr(p, "edit").filter(|v| *v != "none") {
                    protection = json!({"edit": edit, "enforced": matches!(attr(p, "enforcement"), Some("1" | "true"))});

                    for (source, output) in [
                        ("hash", "hash"),
                        ("salt", "salt"),
                        ("cryptSpinCount", "spinCount"),
                        ("cryptAlgorithmSid", "algorithmSid"),
                    ] {
                        if let Some(v) = attr(p, source) {
                            protection[output] =
                                if output == "spinCount" || output == "algorithmSid" {
                                    json!(v.parse::<u64>().unwrap_or_default())
                                } else {
                                    json!(v)
                                };
                        }
                    }
                }
            }
        }
    }

    let sources = archive
        .entries
        .keys()
        .filter(|name| name.starts_with("customXml/item") && name.ends_with(".xml"))
        .find_map(|name| {
            archive
                .optional_xml(name)
                .filter(|xml| xml.contains("Sources"))
        })
        .map(|xml| crate::sources::parse_sources(&xml))
        .unwrap_or_default();

    Ok(json!({
        "ok": true,
        "blocks": blocks,
        "comments": comments(archive),
        "footnotes": note_part(archive, "footnote"),
        "endnotes": note_part(archive, "endnote"),
        "sources": sources,
        "inks": inks,
        "protection": protection,
        "headerText": header,
        "footerText": footer,
        "footerHasPageNumber": footer_data.as_ref().is_some_and(|value| value.1),
        "watermarkText": watermark_text(archive),
        "titlePg": descendants(body, "titlePg").next().is_some(),
        "evenAndOddHeaders": even_odd,
        "headingStyleIds": headings.iter().map(|(id,level)| (level.to_string(), id.clone())).collect::<HashMap<_,_>>(),
        "listParagraphStyleId": style_list.iter().filter_map(|s| s["styleId"].as_str()).find(|id| id.eq_ignore_ascii_case("listparagraph")),
        "themeFonts": theme_fonts,
        "themeColors": theme_colors,
        "styles": style_list,
        "docDefaults": defaults,
        "numbering": numbering
    }))
}

pub fn parse_docx(data: &[u8]) -> Result<Value, String> {
    parse_document(&DocxArchive::open(data)?)
}
