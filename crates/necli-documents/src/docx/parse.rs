use super::super::office_json::{read_parts, Parts};
use super::{
    chart,
    models::{Block, CommentInfo, ParaFormat, ParsedDoc, RevisionInfo, Run, TOTAL_PAGES_MARK},
    notes::parse_notes_xml,
    serialization::paragraph_format_to_json,
    symbol_fonts::{decode_symbol_char, decode_symbol_text},
    table_format as tf, theme,
    xml_utils::{self as x, XNode},
};
use crate::core::models::primitives::JsonMap;
use base64::{engine::general_purpose::STANDARD, Engine};
use indexmap::IndexMap;
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{BTreeSet, HashMap, HashSet};
use std::sync::LazyLock;
macro_rules! re {
    ($p:literal) => {{
        static R: LazyLock<Regex> = LazyLock::new(|| Regex::new($p).unwrap());
        &*R
    }};
}
macro_rules! obj { ($($t:tt)*)=>{{let Value::Object(m)=json!({$($t)*})else{unreachable!()};m}}; }
type Maps = IndexMap<String, JsonMap>;
fn some<T>(v: Vec<T>) -> Option<Vec<T>> {
    (!v.is_empty()).then_some(v)
}
fn string(s: Option<&str>) -> Option<String> {
    s.map(str::to_owned)
}
fn part<'a>(parts: &'a Parts, key: &str) -> Option<&'a str> {
    std::str::from_utf8(parts.get(key)?).ok()
}
fn xml_part(parts: &Parts, key: &str) -> Option<XNode> {
    x::root(part(parts, key)?).ok()
}
pub(super) fn resolve_part_target(base: &str, target: &str) -> String {
    let mut segs = if target.starts_with('/') {
        vec![]
    } else {
        base.split('/').collect::<Vec<_>>()
    };
    for seg in target.split('/') {
        match seg {
            "" | "." => {}
            ".." if !segs.is_empty() && segs.last() != Some(&"..") => {
                segs.pop();
            }
            _ => segs.push(seg),
        }
    }
    segs.join("/")
}
fn plain_text(n: &XNode) -> String {
    n.all("w:t").iter().map(|n| n.text()).collect()
}
#[derive(Default)]
struct Context {
    parts: Parts,
    lean: bool,
    media: bool,
    raw: bool,
    rels: Maps,
    styles: Maps,
    numbering: Maps,
    chart_parts: JsonMap,
    note_numbers: HashMap<String, usize>,
    theme_colors: Option<JsonMap>,
}
fn parse_rels(parts: &Parts, path: &str) -> Maps {
    let Some(node) = xml_part(parts, path).filter(|n| n.name == "Relationships") else {
        return Maps::new();
    };
    node.named("Relationship").filter_map(|r|Some((r.attr("Id")?.to_owned(),obj!("target":r.attr("Target").unwrap_or(""),"type":r.attr("Type").unwrap_or(""),"targetMode":r.attr("TargetMode"))))).collect()
}
fn color_from(n: &XNode, colors: Option<&JsonMap>) -> Option<String> {
    let c = n.child("w:color")?;
    if let (Some(color), Some(theme)) = (c.attr("w:themeColor"), colors) {
        if let Some(rgb) =
            theme::resolve_theme_color(color, theme, c.attr("w:themeTint"), c.attr("w:themeShade"))
        {
            return Some(rgb);
        }
    }
    string(c.attr("w:val").filter(|v| !matches!(*v, "auto" | "")))
}
pub fn extract_para_format(p: &XNode) -> Option<ParaFormat> {
    let mut f = ParaFormat {
        bidi: p.prop("w:bidi"),
        page_break_before: p.prop("w:pageBreakBefore"),
        keep_next: p.prop("w:keepNext"),
        keep_lines: p.prop("w:keepLines"),
        contextual_spacing: p.prop("w:contextualSpacing"),
        ..Default::default()
    };
    f.align = string(match p.val("w:jc") {
        Some("left" | "start") => Some(if f.bidi { "right" } else { "left" }),
        Some("right" | "end") => Some(if f.bidi { "left" } else { "right" }),
        Some("both") => Some("justify"),
        Some(s @ ("center" | "distribute")) => Some(s),
        _ => None,
    });
    if let Some(s) = p.child("w:spacing") {
        if let Some(line) = s.num("w:line").filter(|v| *v > 0) {
            let rule = s.attr("w:lineRule").unwrap_or("auto");
            f.line_raw_twips = Some(line);
            f.line_rule = Some(rule.to_owned());
            if rule == "auto" {
                f.line_spacing = format!("{:.2}", line as f64 / 240.).parse().ok()
            }
        }
        f.space_before = s.num("w:before");
        f.space_after = s.num("w:after");
    }
    if let Some(i) = p.child("w:ind") {
        f.indent_left = i.num("w:left").or_else(|| i.num("w:start"));
        f.indent_right = i.num("w:right").or_else(|| i.num("w:end"));
        f.indent_first_line = if i.attr("w:firstLine").is_some() {
            i.num("w:firstLine")
        } else {
            i.num("w:hanging").and_then(i64::checked_neg)
        };
    }
    if matches!(p.val("w:widowControl"), Some("0" | "false")) {
        f.widow_control = Some(false)
    }
    f.shading_fill = string(
        p.child("w:shd")
            .and_then(|n| n.attr("w:fill"))
            .filter(|v| !matches!(*v, "auto" | "")),
    );
    if let Some(b) = p.child("w:pBdr") {
        let borders: String = [
            ("w:top", 't'),
            ("w:bottom", 'b'),
            ("w:left", 'l'),
            ("w:right", 'r'),
        ]
        .into_iter()
        .filter(|(k, _)| b.child(k).is_some_and(|n| n.attr("w:val") != Some("none")))
        .map(|(_, c)| c)
        .collect();
        if !borders.is_empty() {
            f.borders = Some(borders)
        }
    }
    if let Some(tabs) = p.child("w:tabs") {
        f.tab_stops = some(
            tabs.named("w:tab")
                .filter_map(|t| {
                    let pos = t.num("w:pos")?;
                    let val = t
                        .attr("w:val")
                        .filter(|v| {
                            matches!(
                                *v,
                                "left" | "center" | "right" | "decimal" | "bar" | "clear"
                            )
                        })
                        .unwrap_or("left");
                    let mut stop = obj!("pos":pos,"val":val);
                    if let Some(s @ ("dot" | "hyphen" | "underscore" | "heavy" | "middleDot")) =
                        t.attr("w:leader")
                    {
                        stop.insert("leader".into(), json!(s));
                    }
                    Some(stop)
                })
                .collect(),
        )
    }
    if let Some(fr) = p.child("w:framePr") {
        if let Some(s @ ("drop" | "margin")) = fr.attr("w:dropCap") {
            f.drop_cap =
                Some(obj!("type":s,"lines":fr.num("w:lines").filter(|i|*i!=0).unwrap_or(3)))
        }
    }
    (f != ParaFormat::default()).then_some(f)
}
pub(super) fn token_text(n: &XNode) -> Option<String> {
    Some(match n.name.as_str() {
        "w:t" | "w:delText" => n.text(),
        "w:tab" => "\t".into(),
        "w:cr" => "\n".into(),
        "w:br" => if n.attr("w:type") == Some("page") {
            "\u{c}"
        } else {
            "\n"
        }
        .into(),
        "w:noBreakHyphen" => "‑".into(),
        "w:sym" => {
            let code = u32::from_str_radix(n.attr("w:char")?, 16).ok()?;
            decode_symbol_char(n.attr("w:font").unwrap_or(""), code)
                .or_else(|| char::from_u32(code))?
                .to_string()
        }
        _ => return None,
    })
}
fn build_run(n: &XNode, link: Option<&JsonMap>, theme: Option<&JsonMap>) -> Option<Run> {
    let text = n.tags().filter_map(token_text).collect::<String>();
    if text.is_empty() {
        return None;
    }
    let mut run = Run {
        text,
        link: link.cloned(),
        ..Default::default()
    };
    if let Some(p) = n.child("w:rPr") {
        run.raw_r_pr = x::serialize_xnode(p).ok();
        run.style_id = string(
            p.val("w:rStyle")
                .filter(|s| !matches!(*s, "Hyperlink" | "")),
        );
        run.hidden = p.prop("w:vanish");
        run.bold = p.prop("w:b");
        run.italic = p.prop("w:i");
        run.underline = p.prop("w:u");
        run.strike = p.prop("w:strike");
        run.color = color_from(p, theme);
        run.size_half_points = p.val("w:sz").and_then(|s| s.parse().ok());
        run.font = p.child("w:rFonts").and_then(|f| {
            ["w:eastAsia", "w:ascii", "w:hAnsi"]
                .into_iter()
                .find_map(|k| string(f.attr(k).filter(|v| !v.is_empty())))
        });
        run.char_spacing_twips = p.val("w:spacing").and_then(|s| s.parse().ok());
        run.char_scale_pct = p.val("w:w").and_then(|s| s.parse().ok()).filter(|v| *v > 0);
        run.highlight = string(p.val("w:highlight").filter(|s| !matches!(*s, "none" | "")));
        run.vert_align = string(
            p.val("w:vertAlign")
                .filter(|s| matches!(*s, "superscript" | "subscript")),
        );
        run.em = string(p.val("w:em").filter(|s| !matches!(*s, "none" | "")));
        if let Some(text) = run
            .font
            .as_ref()
            .and_then(|s| decode_symbol_text(s, &run.text))
        {
            run.text = text;
            run.font = None;
            run.raw_r_pr = run
                .raw_r_pr
                .map(|s| re!(r"<w:rFonts[^>]*/>").replace_all(&s, "").into_owned());
        }
    }
    Some(run)
}
fn merge_runs(runs: Vec<Run>) -> Vec<Run> {
    let mut out: Vec<Run> = Vec::new();
    for mut r in runs {
        if let Some(prev) = out.last_mut().filter(|_| {
            r.note_ref.is_none()
                && r.xe_term.is_none()
                && r.ref_field.is_none()
                && r.instr_field.is_none()
                && r.math.is_none()
                && r.ruby.is_none()
        }) {
            let mut a = std::mem::take(&mut prev.text);
            let b = std::mem::take(&mut r.text);
            if r == *prev {
                a.push_str(&b);
                prev.text = a;
                continue;
            }
            prev.text = a;
            r.text = b;
        }
        out.push(r)
    }
    out
}
fn simple_instr(s: &str) -> bool {
    re!(r"^\s*(DATE|TIME|CREATEDATE|SAVEDATE|NUMPAGES|FILENAME|AUTHOR|PAGE)\b").is_match(s)
}
#[derive(Clone, Default)]
struct Revision {
    movement: Option<String>,
    ins: Option<RevisionInfo>,
    del: Option<RevisionInfo>,
}
struct RunReader<'a> {
    ctx: &'a Context,
    xml: &'a str,
    runs: Vec<Run>,
    complete: HashSet<String>,
    active: BTreeSet<String>,
    depth: usize,
    instr: String,
    cached: String,
    separated: bool,
}
impl RunReader<'_> {
    fn push(&mut self, mut run: Run, rev: &Revision) {
        run.comment_ids = some(self.active.iter().cloned().collect());
        run.ins = rev.ins.clone();
        run.del_ = rev.del.clone();
        run.move_revision = rev.movement.clone();
        self.runs.push(run)
    }
    fn finish_field(&mut self, rev: &Revision) {
        let instr = std::mem::take(&mut self.instr);
        let text = std::mem::take(&mut self.cached);
        self.separated = false;
        if let Some(m) = re!(r#"^\s*XE\s+(?:"([^"]*)"|(\S+))"#).captures(&instr) {
            self.push(
                Run {
                    xe_term: m.get(1).or_else(|| m.get(2)).map(|m| m.as_str().to_owned()),
                    ..Default::default()
                },
                rev,
            )
        } else if let Some(m) = re!(r#"^\s*REF\s+(?:"([^"]+)"|([^\s\\]+))"#).captures(&instr) {
            let name = m.get(1).or_else(|| m.get(2)).unwrap().as_str();
            self.push(
                Run {
                    text: if text.is_empty() {
                        name.to_owned()
                    } else {
                        text
                    },
                    ref_field: Some(name.into()),
                    ..Default::default()
                },
                rev,
            )
        } else if simple_instr(&instr) {
            self.push(
                Run {
                    text: if text.is_empty() { " ".into() } else { text },
                    instr_field: Some(instr.trim().into()),
                    ..Default::default()
                },
                rev,
            )
        }
    }
    fn handle_run(&mut self, n: &XNode, link: Option<&JsonMap>, rev: &Revision) {
        let built = build_run(n, link, self.ctx.theme_colors.as_ref());
        if let Some(f) = n.child("w:fldChar") {
            let t = f.attr("w:fldCharType").unwrap_or("");
            if t != "end" {
                if let Some(run) = built {
                    if self.depth == 0 {
                        self.push(run, rev)
                    } else if self.depth == 1 && self.separated {
                        self.cached.push_str(&run.text)
                    }
                }
                if t == "begin" {
                    self.depth += 1;
                    if self.depth == 1 {
                        self.instr.clear();
                        self.cached.clear();
                        self.separated = false
                    }
                } else if t == "separate" && self.depth == 1 {
                    self.separated = true
                }
            } else {
                self.depth = self.depth.saturating_sub(1);
                if self.depth == 0 {
                    self.finish_field(rev);
                    if let Some(run) = built {
                        self.push(run, rev)
                    }
                }
            }
            return;
        }
        if self.depth > 0 {
            if self.depth == 1 {
                if let Some(i) = n.child("w:instrText") {
                    self.instr.push_str(&i.text())
                } else if self.separated {
                    if let Some(r) = built {
                        self.cached.push_str(&r.text)
                    }
                }
            }
            return;
        }
        if let Some(ruby) = n.child("w:ruby") {
            let txt = |name: &str| {
                ruby.child(name)
                    .into_iter()
                    .flat_map(|p| p.named("w:r"))
                    .flat_map(|r| r.named("w:t"))
                    .map(XNode::text)
                    .collect::<String>()
            };
            self.push(
                Run {
                    text: txt("w:rubyBase"),
                    ruby: Some(obj!("rt":txt("w:rt"),"xml":ruby.raw(self.xml))),
                    ..Default::default()
                },
                rev,
            );
            return;
        }
        if n.child("w:footnoteReference").is_some() || n.child("w:endnoteReference").is_some() {
            let mut segment = XNode::default();
            segment.children.extend(n.child("w:rPr").cloned());
            let props = segment.children.len();
            for token in n.tags().filter(|t| t.name != "w:rPr") {
                let kind = match token.name.as_str() {
                    "w:footnoteReference" => "footnote",
                    "w:endnoteReference" => "endnote",
                    _ => {
                        segment.children.push(token.clone());
                        continue;
                    }
                };
                if let Some(run) = build_run(&segment, link, self.ctx.theme_colors.as_ref()) {
                    self.push(run, rev);
                }
                segment.children.truncate(props);
                if let Some(id) = token.attr("w:id") {
                    let text = self
                        .ctx
                        .note_numbers
                        .get(&format!("{kind}:{id}"))
                        .map_or_else(|| "*".into(), ToString::to_string);
                    self.push(
                        Run {
                            text,
                            note_ref: Some(obj!("kind":kind,"id":id)),
                            ..Default::default()
                        },
                        rev,
                    );
                }
            }
            if let Some(run) = build_run(&segment, link, self.ctx.theme_colors.as_ref()) {
                self.push(run, rev);
            }
            return;
        }
        if let Some(r) = built {
            self.push(r, rev)
        }
    }
    fn walk(&mut self, p: &XNode, link: Option<&JsonMap>, rev: &Revision) {
        for n in p.tags() {
            match n.name.as_str() {
                "w:commentRangeStart" | "w:commentRangeEnd" => {
                    if let Some(id) = n.attr("w:id").filter(|id| self.complete.contains(*id)) {
                        if n.name == "w:commentRangeStart" {
                            self.active.insert(id.into());
                        } else {
                            self.active.remove(id);
                        }
                    }
                }
                "w:ins" | "w:del" | "w:moveFrom" | "w:moveTo" => {
                    let info = RevisionInfo {
                        author: n.attr("w:author").unwrap_or("").into(),
                        date: string(n.attr("w:date")),
                        id: string(n.attr("w:id")),
                    };
                    let mut next = rev.clone();
                    if n.name == "w:moveFrom" {
                        next.movement = Some("from".into());
                    }
                    if n.name == "w:moveTo" {
                        next.movement = Some("to".into());
                    }
                    if matches!(n.name.as_str(), "w:ins" | "w:moveTo") {
                        next.ins = Some(info)
                    } else {
                        next.del = Some(info)
                    }
                    self.walk(n, link, &next)
                }
                "w:r" => self.handle_run(n, link, rev),
                "m:oMath" => self.push(
                    Run {
                        text: math_preview(n),
                        math: Some(obj!("omml":n.raw(self.xml))),
                        ..Default::default()
                    },
                    rev,
                ),
                "w:hyperlink" => {
                    let mut lk = JsonMap::new();
                    let relationship = n.attr("r:id").filter(|s| !s.is_empty());
                    let href = if let Some(rid) = relationship {
                        self.ctx
                            .rels
                            .get(rid)
                            .and_then(|r| r["target"].as_str())
                            .unwrap_or("")
                            .to_owned()
                    } else {
                        n.attr("w:anchor")
                            .filter(|s| !s.is_empty())
                            .map_or_else(String::new, |v| format!("#{v}"))
                    };
                    lk.insert("href".into(), json!(href));
                    if let Some(rid) = relationship {
                        lk.insert("rId".into(), json!(rid));
                    }
                    if let Some(v) = n.attr("w:tooltip").filter(|s| !s.is_empty()) {
                        lk.insert("tooltip".into(), json!(v));
                    }
                    self.walk(n, Some(&lk), rev)
                }
                "w:smartTag" | "w:sdt" | "w:sdtContent" => self.walk(n, link, rev),
                _ => {}
            }
        }
    }
}
fn build_text_paragraph(mut block: Block, n: &XNode, xml: &str, ctx: &Context) -> Block {
    let ids = |tag: &str| {
        n.all_except(tag, &["w:txbxContent"])
            .into_iter()
            .filter_map(|n| string(n.attr("w:id")))
            .collect::<Vec<_>>()
    };
    let starts = ids("w:commentRangeStart");
    let ends = ids("w:commentRangeEnd");
    let complete = starts
        .iter()
        .filter(|id| ends.contains(id))
        .cloned()
        .collect::<HashSet<_>>();
    block.comment_starts = some(
        starts
            .into_iter()
            .filter(|id| !complete.contains(id))
            .collect(),
    );
    block.comment_ends = some(
        ends.into_iter()
            .filter(|id| !complete.contains(id))
            .collect(),
    );
    let mut reader = RunReader {
        ctx,
        xml,
        runs: vec![],
        complete,
        active: BTreeSet::new(),
        depth: 0,
        instr: String::new(),
        cached: String::new(),
        separated: false,
    };
    reader.walk(n, None, &Revision::default());
    block.runs = Some(merge_runs(reader.runs));
    let (mut names, mut hidden) = (vec![], vec![]);
    for b in n.all_except("w:bookmarkStart", &["w:txbxContent"]) {
        if let Some(name) = b.attr("w:name").filter(|s| !s.is_empty()) {
            let list = if name.starts_with('_') {
                &mut hidden
            } else {
                &mut names
            };
            if !list.iter().any(|s| s == name) {
                list.push(name.to_owned())
            }
        }
    }
    block.bookmarks = some(names);
    block.hidden_bookmarks = some(hidden);
    block.move_revision = if n.deep("w:moveFrom").is_some() {
        Some("from".into())
    } else if n.deep("w:moveTo").is_some() {
        Some("to".into())
    } else {
        None
    };
    block.r#type = "paragraph".into();
    if let Some(p) = n.child("w:pPr") {
        block.style_id = string(p.val("w:pStyle"));
        block.format = extract_para_format(p);
        if p.start == n.open_end {
            block.raw_p_pr = Some(p.raw(xml).into())
        }
        let style = block.style_id.as_ref().and_then(|id| ctx.styles.get(id));
        let num_id = p
            .val("w:numPr/w:numId")
            .or_else(|| style?.get("numId")?.as_str());
        if let Some(id) = num_id.filter(|s| !s.is_empty() && *s != "0") {
            let level = p
                .val("w:numPr/w:ilvl")
                .or_else(|| style?.get("ilvl")?.as_str())
                .and_then(|s| s.parse::<i64>().ok())
                .unwrap_or(0);
            let kind = ctx
                .numbering
                .get(id)
                .map(|m| {
                    let levels = &m["levels"];
                    let fmt = levels.get(level.to_string()).unwrap_or(&levels["0"]);
                    if fmt["numFmt"] == "bullet" {
                        "bullet"
                    } else {
                        "ordered"
                    }
                })
                .unwrap_or("bullet");
            block.r#type = "listItem".into();
            block.list = Some(obj!("kind":kind,"numId":id,"ilvl":level));
            return block;
        }
        if let Some(level) = p
            .val("w:outlineLvl")
            .and_then(|v| v.parse::<i64>().ok())
            .and_then(|v| v.checked_add(1))
            .or_else(|| style?.get("headingLevel")?.as_i64())
            .filter(|v| (1..=9).contains(v))
        {
            block.r#type = "heading".into();
            block.level = Some(level)
        }
    }
    block
}
fn table_distance(n: &XNode) -> Option<i64> {
    match n.attr("w:type") {
        Some("nil") => Some(0),
        None | Some("dxa") => n.num("w:w"),
        _ => None,
    }
}
fn cell_margins(n: &XNode) -> JsonMap {
    let mut m = JsonMap::new();
    for side in ["top", "left", "bottom", "right"] {
        let logical = match side {
            "left" => "start",
            "right" => "end",
            s => s,
        };
        if let Some(width) = n
            .child(&format!("w:{logical}"))
            .or_else(|| n.child(&format!("w:{side}")))
            .and_then(table_distance)
        {
            m.insert(side.into(), json!(width));
        }
    }
    m
}
fn insert_nonempty(m: &mut JsonMap, k: &str, v: JsonMap) {
    if !v.is_empty() {
        m.insert(k.into(), Value::Object(v));
    }
}
fn math_preview(n: &XNode) -> String {
    let part = |name| n.child(name).map(math_preview).unwrap_or_default();
    match n.name.as_str() {
        "m:t" => n.text(),
        "m:f" => format!("({})/({})", part("m:num"), part("m:den")),
        "m:sSup" => format!("{}^({})", part("m:e"), part("m:sup")),
        "m:sSub" => format!("{}_({})", part("m:e"), part("m:sub")),
        "m:sSubSup" => format!("{}_({})^({})", part("m:e"), part("m:sub"), part("m:sup")),
        "m:rad" if part("m:deg").is_empty() => format!("√({})", part("m:e")),
        "m:rad" => format!("root({}, {})", part("m:deg"), part("m:e")),
        "m:d" => format!(
            "{}{}{}",
            n.path("m:dPr/m:begChr")
                .and_then(|v| v.attr("m:val"))
                .unwrap_or("("),
            part("m:e"),
            n.path("m:dPr/m:endChr")
                .and_then(|v| v.attr("m:val"))
                .unwrap_or(")")
        ),
        "m:nary" => format!(
            "{}_({})^({}) {}",
            n.path("m:naryPr/m:chr")
                .and_then(|v| v.attr("m:val"))
                .unwrap_or("∫"),
            part("m:sub"),
            part("m:sup"),
            part("m:e")
        ),
        "m:mr" => n
            .named("m:e")
            .map(math_preview)
            .collect::<Vec<_>>()
            .join(", "),
        "m:m" => format!(
            "[{}]",
            n.named("m:mr")
                .map(math_preview)
                .collect::<Vec<_>>()
                .join("; ")
        ),
        _ => n.tags().map(math_preview).collect(),
    }
}
fn extract_cell(tc: &XNode) -> Value {
    let mut cell = JsonMap::new();
    if let Some(p) = tc.child("w:tcPr") {
        if let Some(span) = p
            .val("w:gridSpan")
            .and_then(|v| v.parse::<i64>().ok())
            .filter(|v| *v > 1)
        {
            cell.insert("colSpan".into(), json!(span));
        }
        for tag in ["vMerge", "hMerge"] {
            if let Some(e) = p.child(&format!("w:{tag}")) {
                cell.insert(
                    tag.into(),
                    json!(if e.attr("w:val") == Some("restart") {
                        "restart"
                    } else {
                        "continue"
                    }),
                );
            }
        }
        if let Some(s) = p.child("w:shd") {
            if s.attr("w:val") == Some("nil") {
                cell.insert("fill".into(), json!("none"));
            } else if let Some(fill) = s.attr("w:fill").filter(|s| !matches!(*s, "auto" | "")) {
                cell.insert("fill".into(), json!(fill));
            }
        }
        if let Some(b) = p.child("w:tcBorders") {
            insert_nonempty(&mut cell, "borders", tf::border_model(b))
        }
        if let Some(v @ ("center" | "bottom" | "top")) = p.val("w:vAlign") {
            cell.insert("vAlign".into(), json!(v));
        }
        if let Some(m) = p.child("w:tcMar") {
            insert_nonempty(&mut cell, "margins", cell_margins(m))
        }
    }
    let nested = x::children_through_sdt(tc, "w:tbl")
        .into_iter()
        .filter_map(extract_table)
        .collect::<Vec<_>>();
    if !nested.is_empty() {
        cell.insert("nestedTables".into(), Value::Array(nested));
    }
    let mut paras = Vec::new();
    for p in x::children_through_sdt(tc, "w:p") {
        let text = visible_text(p);
        if ["w:ins", "w:del", "w:moveFrom", "w:moveTo"]
            .iter()
            .any(|name| p.deep(name).is_some())
        {
            cell.insert("hasRevisions".into(), json!(true));
        }
        let fmt = p.child("w:pPr").and_then(extract_para_format);
        if let Some(align @ ("left" | "center" | "right" | "justify")) =
            fmt.as_ref().and_then(|f| f.align.as_deref())
        {
            cell.entry("align").or_insert(json!(align));
        }
        let mut layout = paragraph_format_to_json(fmt.as_ref()).unwrap_or_default();
        layout.retain(|k, _| {
            matches!(
                k.as_str(),
                "spaceBefore"
                    | "spaceAfter"
                    | "lineSpacing"
                    | "lineRawTwips"
                    | "lineRule"
                    | "indentLeft"
                    | "indentRight"
                    | "indentFirstLine"
            )
        });
        paras.push(if layout.is_empty() {
            json!(text)
        } else {
            json!({"text":text,"format":layout})
        })
    }
    while paras.len() > 1 && paras.last().is_some_and(|s| s == "") {
        paras.pop();
    }
    cell.insert("paras".into(), json!(paras));
    Value::Object(cell)
}
fn extract_table(n: &XNode) -> Option<Value> {
    let widths = n
        .child("w:tblGrid")
        .into_iter()
        .flat_map(|g| g.named("w:gridCol"))
        .map(|c| {
            c.attr("w:w")
                .and_then(|v| v.parse::<f64>().ok())
                .unwrap_or(0.)
        })
        .collect::<Vec<_>>();
    let mut rows = vec![];
    let mut props = JsonMap::new();
    for tr in x::children_through_sdt(n, "w:tr") {
        let mut cells: Vec<Value> = Vec::new();
        for tc in x::children_through_sdt(tr, "w:tc") {
            let cell = extract_cell(tc);
            if let Some(prev) = cells.last_mut().filter(|_| cell["hMerge"] == "continue") {
                prev["colSpan"] = json!(prev["colSpan"]
                    .as_i64()
                    .unwrap_or(1)
                    .saturating_add(cell["colSpan"].as_i64().unwrap_or(1)));
                continue;
            }
            cells.push(cell)
        }
        if !cells.is_empty() {
            insert_nonempty(
                &mut props,
                &rows.len().to_string(),
                tf::row_format_model(tr),
            );
            rows.push(cells)
        }
    }
    if rows.is_empty() {
        return None;
    }
    let mut model = obj!("rows":rows);
    let sum = widths.iter().sum::<f64>();
    if sum > 0. {
        model.insert(
            "colWidthsPct".into(),
            json!(widths.iter().map(|w| w / sum * 100.).collect::<Vec<_>>()),
        );
        model.insert(
            "colWidthsTwips".into(),
            json!(widths.iter().map(|w| *w as i64).collect::<Vec<_>>()),
        );
    }
    let hdr = tf::row_header_count(n);
    model.insert("headerRows".into(), json!(hdr));
    model.insert("header".into(), json!(hdr > 0));
    insert_nonempty(&mut model, "rowProperties", props);
    if let Some(p) = n.child("w:tblPr") {
        model.extend(tf::width_model(p));
        if let Some(v) = p.child("w:tblLook") {
            insert_nonempty(&mut model, "look", tf::table_look_model(v))
        }
        if let Some(v) = p.child("w:tblBorders") {
            insert_nonempty(&mut model, "borders", tf::border_model(v))
        }
        if let Some(v) = p.child("w:tblCellMar") {
            insert_nonempty(&mut model, "cellMargins", cell_margins(v))
        }
        if let Some(v) = p.child("w:tblCellSpacing").and_then(table_distance) {
            model.insert("cellSpacing".into(), json!(v));
        }
    }
    Some(Value::Object(model))
}
fn image_meta(b: &mut Block, n: &XNode) {
    if let Some(e) = n.deep("wp:extent") {
        let px = |k| {
            e.num(k)
                .filter(|v| *v >= 0)
                .map(|v| (v as f64 / x::EMU_PER_PX as f64).round_ties_even() as i64)
        };
        b.image_width_px = px("cx");
        b.image_height_px = px("cy")
    }
    b.image_align = string(match n.deep("w:jc").and_then(|c| c.attr("w:val")) {
        Some("center") => Some("center"),
        Some("right" | "end") => Some("right"),
        _ => None,
    });
    if let Some(anchor) = n.deep("wp:anchor") {
        b.image_wrap = Some(if anchor.attr("behindDoc") == Some("1") {
            "behind".into()
        } else if anchor.child("wp:wrapTopAndBottom").is_some() {
            "topBottom".into()
        } else if let Some(wrap) = anchor.tags().find(|c| {
            matches!(
                c.name.as_str(),
                "wp:wrapSquare" | "wp:wrapTight" | "wp:wrapThrough"
            )
        }) {
            let side = anchor
                .path("wp:positionH/wp:align")
                .map(XNode::text)
                .filter(|s| matches!(s.as_str(), "left" | "right"))
                .unwrap_or_else(|| {
                    if wrap.attr("wrapText") == Some("left") {
                        "right"
                    } else {
                        "left"
                    }
                    .to_owned()
                });
            format!("{}-{side}", wrap.name[7..].to_ascii_lowercase())
        } else {
            "front".into()
        })
    }
}
fn media_data_url(ctx: &Context, rid: &str, ink: bool) -> Option<String> {
    let rel = ctx.rels.get(rid)?;
    let target = rel["target"].as_str()?;
    if rel["targetMode"] == "External" || re!("(?i)^https?://").is_match(target) {
        return (!ink).then(|| target.to_string());
    }
    let path = resolve_part_target("word", target);
    let bytes = ctx.parts.get(&path)?;
    let ext = path.rsplit('.').next()?.to_ascii_lowercase();
    let mime = match ext.as_str() {
        "jpg" | "jpeg" => "jpeg",
        "tif" | "tiff" => "tiff",
        "svg" => "svg+xml",
        "emf" | "wmf" | "png" | "gif" | "bmp" | "webp" => &ext,
        _ => return None,
    };
    if ctx.lean && !ctx.media {
        return Some(String::new());
    }
    Some(format!(
        "data:image/{mime};base64,{}",
        STANDARD.encode(bytes)
    ))
}
fn passthrough(mut b: Block, label: &str, text: Option<String>) -> Block {
    b.r#type = "passthrough".into();
    b.label = Some(label.into());
    b.preview_text = text;
    b
}
fn field_display(n: &XNode, toc: Option<i64>) -> Option<JsonMap> {
    if let Some(level) = toc {
        let tab = n
            .all_except("w:tab", &["w:pPr", "w:rPr"])
            .first()
            .map(|c| c.start)
            .unwrap_or(usize::MAX);
        let (mut left, mut right) = (String::new(), String::new());
        for t in n.all("w:t") {
            if t.start < tab {
                left.push_str(&t.text())
            } else {
                right.push_str(&t.text())
            }
        }
        let mut d = obj!("kind":"tocLine","left":left.trim(),"right":right.trim(),"level":level);
        if let Some(a) = n.deep("w:hyperlink").and_then(|c| c.attr("w:anchor")) {
            d.insert("anchor".into(), json!(a));
        }
        return Some(d);
    }
    let visible = plain_text(n);
    if !visible.trim().is_empty() {
        Some(obj!("kind":"text","left":visible.trim()))
    } else if n
        .all("w:br")
        .iter()
        .any(|c| c.attr("w:type") == Some("page"))
    {
        Some(obj!("kind":"pageBreak"))
    } else {
        None
    }
}
fn field_label(instr: &str) -> String {
    let k = instr.split_whitespace().next().unwrap_or("").to_uppercase();
    match k.as_str() {
        "TOC" => "Auto TOC",
        "PAGE" => "Page number field",
        "NUMPAGES" => "Page count field",
        "REF" => "Cross-reference field",
        "SEQ" => "Caption number field",
        "HYPERLINK" => "Hyperlink field",
        "DATE" => "Date field",
        "" => "Field",
        _ => return format!("Field ({k})"),
    }
    .into()
}
fn sdt_meta(n: &XNode, open: &str, close: &str) -> JsonMap {
    let p = n.child("w:sdtPr");
    let alias = p.and_then(|p| p.val("w:alias")).unwrap_or("");
    let tag = p.and_then(|p| p.val("w:tag")).unwrap_or("");
    let has = |k| p.is_some_and(|n| n.child(k).is_some());
    let control = if has("w:date") {
        "date"
    } else if has("w:dropDownList") || has("w:comboBox") {
        "dropdown"
    } else if has("w:checkbox") {
        "checkbox"
    } else {
        "text"
    };
    obj!("alias":alias,"tag":tag,"controlType":control,"openXml":open,"closeXml":close)
}
fn build_block(i: usize, node: &XNode, xml: &str, ctx: &mut Context) -> Block {
    let raw = node.raw(xml);
    let mut b = Block {
        id: format!("b{i}"),
        docx_index: Some(i as i64),
        original_xml: (!ctx.lean || ctx.raw || node.name == "w:sectPr").then(|| raw.to_owned()),
        ..Default::default()
    };
    match node.name.as_str() {
        "w:sectPr" => {
            b.hidden = true;
            return passthrough(b, "Section properties", None);
        }
        "w:tbl" => {
            b.r#type = "table".into();
            b.table = extract_table(node);
            let rows = b.table.as_ref().and_then(|t| t["rows"].as_array());
            b.label = Some(format!(
                "Table {}×{}",
                rows.map_or(0, Vec::len),
                rows.and_then(|r| r.first())
                    .and_then(Value::as_array)
                    .map_or(0, Vec::len)
            ));
            b.preview_text = Some(plain_text(node).chars().take(120).collect());
            return b;
        }
        "w:sdt" => return passthrough(b, "Content control", Some(String::new())),
        "w:p" => {}
        name => return passthrough(b, name, Some(String::new())),
    }
    let filtered;
    let n = if raw.contains("necli-ink") || raw.contains("<mc:Fallback") {
        let mut copy = node.clone();
        fn clean(n: &mut XNode) {
            n.children.retain(|c| {
                c.name != "mc:Fallback"
                    && !(c.name == "w:r"
                        && c.deep("wp:docPr")
                            .and_then(|p| p.attr("name"))
                            .is_some_and(|s| s.starts_with("necli-ink")))
            });
            for c in &mut n.children {
                clean(c)
            }
        }
        clean(&mut copy);
        filtered = copy;
        &filtered
    } else {
        node
    };
    if n.deep("w:sectPr").is_some() {
        return passthrough(b, "Section break paragraph", Some(plain_text(n)));
    }
    let count = n.all_except("w:drawing", &["w:txbxContent"]).len();
    let drawing = count != 0;
    if count > 1
        || (drawing
            && !n
                .all_except("w:t", &["w:drawing"])
                .iter()
                .all(|t| t.text().trim().is_empty()))
    {
        b.drawing_count = Some(count);
        return passthrough(b, "Mixed drawing paragraph", Some(visible_text(n)));
    }
    let chart = n.deep("c:chart");
    if drawing && chart.is_none() {
        if let Some(url) = n
            .deep("a:blip")
            .and_then(|c| c.attr("r:embed").or_else(|| c.attr("r:link")))
            .and_then(|id| media_data_url(ctx, id, false))
        {
            b.r#type = "image".into();
            b.label = Some("Image".into());
            b.image_data_url = (!ctx.lean || ctx.media).then_some(url);
            image_meta(&mut b, n);
            return b;
        }
    }
    let style = n.val("w:pPr/w:pStyle").unwrap_or("");
    let toc = re!(r"(?i)^TOC([1-9])$")
        .captures(style)
        .and_then(|c| c[1].parse::<i64>().ok());
    let has_fields = ["w:fldChar", "w:fldSimple", "w:instrText"]
        .iter()
        .any(|s| !n.all_except(s, &["w:txbxContent"]).is_empty());
    let instrs = n
        .all("w:instrText")
        .iter()
        .map(|x| x.text())
        .collect::<Vec<_>>();
    let inline = n.deep("w:fldSimple").is_none()
        && !instrs.is_empty()
        && instrs
            .iter()
            .all(|s| re!(r#"^\s*(XE[\s"]|REF\s)"#).is_match(s) || simple_instr(s));
    if (has_fields && !inline) || (toc.is_some() && style.starts_with("TOC")) {
        let mut label = if has_fields && !inline {
            field_label(instrs.first().map_or("", String::as_str))
        } else {
            "TOC entry".into()
        };
        if toc.is_some() && label != "Auto TOC" {
            label = "TOC entry".into()
        }
        b.field_display = field_display(n, toc);
        return passthrough(b, &label, Some(plain_text(n)));
    }
    if ["w:delInstrText", "w:cellIns", "w:cellDel"]
        .iter()
        .any(|s| n.deep(s).is_some())
    {
        return passthrough(b, "Revised paragraph", Some(plain_text(n)));
    }
    if (n.deep("m:oMath").is_some() || n.deep("m:oMathPara").is_some())
        && (n.deep("m:oMathPara").is_some() || plain_text(n).trim().is_empty())
    {
        let tokens = n.all("m:t").iter().map(|c| c.text()).collect::<Vec<_>>();
        let omml = n
            .all("m:oMath")
            .iter()
            .map(|c| c.raw(xml))
            .collect::<String>();
        let mut fd = obj!("tokens":tokens);
        if !omml.is_empty() {
            fd.insert("omml".into(), json!(omml));
        }
        b.formula_display = Some(fd);
        return passthrough(
            b,
            "Equation",
            Some(n.all("m:oMath").iter().map(|m| math_preview(m)).collect()),
        );
    }
    if n.deep("w:object").is_some() || n.deep("w:pict").is_some() {
        return passthrough(b, "Embedded object", Some(plain_text(n)));
    }
    if drawing {
        if let Some(c) = chart {
            let target = c
                .attr("r:id")
                .and_then(|id| ctx.rels.get(id))
                .filter(|r| r["targetMode"] != "External")
                .and_then(|r| r["target"].as_str())
                .map(|t| resolve_part_target("word", t));
            if let Some(path) = target {
                if let Some(data) = part(&ctx.parts, &path) {
                    if let Some(mut cd) = chart::parse_chart_part_xml(data, &path).ok().flatten() {
                        let mut meta = Block::default();
                        image_meta(&mut meta, n);
                        cd.insert(
                            "align".into(),
                            json!(meta.image_align.as_deref().unwrap_or("left")),
                        );
                        if let Some(w) = meta.image_width_px {
                            cd.insert("widthPx".into(), json!(w));
                        }
                        if let Some(h) = meta.image_height_px {
                            cd.insert("heightPx".into(), json!(h));
                        }
                        if !ctx.lean {
                            ctx.chart_parts.insert(path, json!(data));
                        }
                        if ctx.lean && !ctx.raw {
                            cd.remove("originalXml");
                        }
                        b.chart_display = Some(cd)
                    }
                }
            }
            let title = b
                .chart_display
                .as_ref()
                .and_then(|m| m.get("title"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned();
            return passthrough(b, "Chart", Some(title));
        }
        if n.all_except("w:t", &["w:txbxContent"])
            .iter()
            .all(|c| c.text().trim().is_empty())
        {
            b.decorative = n
                .deep("wp:extent")
                .and_then(|e| e.num("cy"))
                .is_some_and(|cy| (1..=130000).contains(&cy));
            return passthrough(b, "Drawing object", None);
        }
    }
    build_text_paragraph(b, node, xml, ctx)
}
pub fn parse_fragment(xml: &str, index: usize) -> Result<Block, String> {
    let n = x::root(xml)?;
    let mut ctx = Context::default();
    let mut out = vec![];
    let mut elements = vec![];
    let mut group = 0;
    append_blocks(
        &mut out,
        &mut elements,
        &mut group,
        index,
        &n,
        xml,
        &mut ctx,
    );
    out.into_iter()
        .next()
        .ok_or_else(|| "missing document block".into())
}
fn append_blocks(
    out: &mut Vec<Block>,
    elements: &mut Vec<Value>,
    group: &mut usize,
    index: usize,
    n: &XNode,
    xml: &str,
    ctx: &mut Context,
) {
    if let Some(content) = n.child("w:sdtContent").filter(|_| n.name == "w:sdt") {
        let children = content.tags().collect::<Vec<_>>();
        let multi = children.len() >= 2;
        if (!multi && children.len() == 1 && children[0].name == "w:p")
            || (multi
                && children
                    .iter()
                    .all(|c| matches!(c.name.as_str(), "w:p" | "w:tbl")))
        {
            let mut last = children[0].start;
            let mut shell = sdt_meta(
                n,
                &xml[n.start..last],
                &xml[children.last().unwrap().end..n.end],
            );
            if multi {
                shell.insert("group".into(), json!(*group));
                *group += 1;
            }
            for (offset, c) in children.into_iter().enumerate() {
                let mut b = build_block(index + offset, c, xml, ctx);
                if multi {
                    elements.push(json!({"name":c.name,"start":c.start,"end":c.end,"sdtBeforeXml":&xml[last..c.start]}))
                } else {
                    b.original_xml = (!ctx.lean || ctx.raw).then(|| n.raw(xml).into());
                    elements.push(json!({"name":n.name,"start":n.start,"end":n.end}))
                }
                if b.label.is_none() {
                    b.label = Some(
                        ["alias", "tag"]
                            .iter()
                            .find_map(|k| shell[*k].as_str().filter(|s| !s.is_empty()))
                            .unwrap_or("Content control")
                            .into(),
                    )
                }
                b.sdt_shell = Some(shell.clone());
                out.push(b);
                last = c.end;
            }
            return;
        }
    }
    elements.push(json!({"name":n.name,"start":n.start,"end":n.end}));
    out.push(build_block(index, n, xml, ctx));
}
pub fn parse_styles(xml: &str) -> (Maps, Option<JsonMap>) {
    let Ok(node) = x::root(xml) else {
        return Default::default();
    };
    if node.name != "w:styles" {
        return Default::default();
    }
    let mut defaults = JsonMap::new();
    if let Some(p) = node.path("w:docDefaults/w:rPrDefault/w:rPr") {
        if let Some(i) = p.val("w:sz").and_then(|v| v.parse::<i64>().ok()) {
            defaults.insert("sizeHalfPoints".into(), json!(i));
        }
        if let Some(fonts) = p.child("w:rFonts") {
            for (k, key) in [("w:ascii", "asciiFont"), ("w:eastAsia", "eastAsiaFont")] {
                if let Some(v) = fonts.attr(k).filter(|v| !v.is_empty()) {
                    defaults.insert(key.into(), json!(v));
                }
            }
        }
    }
    if let Some(s) = node.path("w:docDefaults/w:pPrDefault/w:pPr/w:spacing") {
        if let Some(line) = s.num("w:line").filter(|v| *v > 0) {
            let rule = s.attr("w:lineRule").unwrap_or("auto");
            defaults.insert("lineRawTwips".into(), json!(line));
            defaults.insert("lineRule".into(), json!(rule));
            if rule == "auto" {
                defaults.insert("lineSpacing".into(), json!(line as f64 / 240.));
            }
        }
        for (k, key) in [
            ("w:after", "spaceAfterTwips"),
            ("w:before", "spaceBeforeTwips"),
        ] {
            if let Some(v) = s.num(k) {
                defaults.insert(key.into(), json!(v));
            }
        }
    }
    let mut styles = Maps::new();
    let mut parents = HashMap::new();
    for s in node.named("w:style") {
        let Some(kind @ ("paragraph" | "character" | "table")) = s.attr("w:type") else {
            continue;
        };
        let Some(id) = s.attr("w:styleId").filter(|v| !v.is_empty()) else {
            continue;
        };
        let name = s.val("w:name").filter(|v| !v.is_empty()).unwrap_or(id);
        let level = if kind == "paragraph" {
            re!(r"(?i)^heading\s*([1-9])$")
                .captures(name)
                .or_else(|| re!("^Heading([1-9])$").captures(id))
                .and_then(|c| c[1].parse::<i64>().ok())
                .or_else(|| {
                    s.val("w:pPr/w:outlineLvl")
                        .and_then(|v| v.parse::<i64>().ok())
                        .filter(|v| (0..=8).contains(v))
                        .map(|l| l + 1)
                })
        } else {
            None
        };
        let mut info = obj!("styleId":id,"name":name,"type":kind,"headingLevel":level);
        for k in ["numId", "ilvl"] {
            if let Some(value) = s.val(&format!("w:pPr/w:numPr/w:{k}")) {
                info.insert(k.into(), json!(value));
            }
        }
        for k in ["semiHidden", "qFormat"] {
            if s.prop(&format!("w:{k}")) {
                info.insert(k.into(), json!(true));
            }
        }
        styles.insert(id.into(), info);
        if let Some(parent) = s.val("w:basedOn") {
            parents.insert(id, parent);
        }
    }
    for id in styles.keys().cloned().collect::<Vec<_>>() {
        let mut cur = id.as_str();
        let mut seen = HashSet::new();
        while seen.insert(cur) {
            let Some(info) = styles.get(cur) else { break };
            let inherited = ["headingLevel", "numId", "ilvl"]
                .into_iter()
                .filter(|key| styles[&id].get(*key).is_none_or(Value::is_null))
                .filter_map(|key| Some((key.to_owned(), info.get(key)?.clone())))
                .collect::<Vec<_>>();
            styles[&id].extend(inherited);
            if let Some(next) = parents.get(cur) {
                cur = next
            } else {
                break;
            }
        }
    }
    (styles, (!defaults.is_empty()).then_some(defaults))
}
fn parse_numbering(parts: &Parts) -> Maps {
    let Some(node) = xml_part(parts, "word/numbering.xml").filter(|n| n.name == "w:numbering")
    else {
        return Maps::new();
    };
    let level = |n: &XNode| json!({"numFmt":n.val("w:numFmt").unwrap_or("decimal"),"lvlText":n.val("w:lvlText").unwrap_or(""),"start":n.val("w:start").and_then(|v|v.parse::<i64>().ok()).unwrap_or(1)});
    let mut abstracts = HashMap::new();
    for a in node.named("w:abstractNum") {
        if let Some(id) = a.attr("w:abstractNumId") {
            abstracts.insert(
                id,
                a.named("w:lvl")
                    .filter_map(|l| Some((l.num("w:ilvl")?.to_string(), level(l))))
                    .collect::<JsonMap>(),
            );
        }
    }
    let mut defs = Maps::new();
    for n in node.named("w:num") {
        let (Some(id), Some(a)) = (n.attr("w:numId"), n.val("w:abstractNumId")) else {
            continue;
        };
        let mut levels = abstracts.get(a).cloned().unwrap_or_default();
        let mut overrides = JsonMap::new();
        for ov in n.named("w:lvlOverride") {
            let Some(i) = ov.num("w:ilvl") else { continue };
            if let Some(start) = ov
                .val("w:startOverride")
                .and_then(|v| v.parse::<i64>().ok())
            {
                overrides.insert(i.to_string(), json!(start));
            }
            if let Some(l) = ov.child("w:lvl") {
                levels.insert(i.to_string(), level(l));
            }
        }
        defs.insert(
            id.into(),
            obj!("numId":id,"abstractNumId":a,"levels":levels,"startOverrides":overrides),
        );
    }
    defs
}
pub(super) fn visible_text(n: &XNode) -> String {
    n.tags()
        .map(|c| match c.name.as_str() {
            "w:t" => c.text(),
            "w:tab" => "\t".into(),
            "w:br" | "w:cr" => "\n".into(),
            "w:del" | "w:moveFrom" | "w:instrText" | "w:pPr" | "w:rPr" | "mc:Fallback" => {
                String::new()
            }
            "w:r" if c.child("w:rPr").is_some_and(|p| p.prop("w:vanish")) => String::new(),
            "m:oMath" => math_preview(c),
            _ => visible_text(c),
        })
        .collect()
}
fn parse_comments(parts: &Parts) -> Vec<CommentInfo> {
    let Some(n) = xml_part(parts, "word/comments.xml").filter(|n| n.name == "w:comments") else {
        return vec![];
    };
    let mut out = vec![];
    let mut by_para = HashMap::new();
    for c in n.named("w:comment") {
        let Some(id) = c.attr("w:id").filter(|s| !s.is_empty()) else {
            continue;
        };
        let paras = c.named("w:p").collect::<Vec<_>>();
        let para_id = string(paras.last().and_then(|p| p.attr("w14:paraId")));
        for p in &paras {
            if let Some(pid) = p.attr("w14:paraId") {
                by_para.insert(pid, out.len());
            }
        }
        out.push(CommentInfo {
            id: id.into(),
            author: c.attr("w:author").unwrap_or("").into(),
            text: paras
                .iter()
                .map(|p| visible_text(p))
                .collect::<Vec<_>>()
                .join("\n"),
            initials: string(c.attr("w:initials")),
            date: string(c.attr("w:date")),
            para_id,
            ..Default::default()
        });
    }
    if let Some(ext) = xml_part(parts, "word/commentsExtended.xml") {
        for ex in ext.all("w15:commentEx") {
            let Some(pid) = ex.attr("w15:paraId") else {
                continue;
            };
            let Some(&i) = by_para.get(pid) else { continue };
            out[i].para_id = Some(pid.into());
            out[i].done |= matches!(ex.attr("w15:done"), Some("1" | "true"));
            if let Some(&j) = ex.attr("w15:paraIdParent").and_then(|pid| by_para.get(pid)) {
                out[i].parent_id = Some(out[j].id.clone())
            }
        }
    }
    out
}
fn parse_protection(n: &XNode) -> Option<JsonMap> {
    let p = n.deep("w:documentProtection")?;
    let edit = p.attr("w:edit").filter(|s| !matches!(*s, "none" | ""))?;
    let mut out = obj!("edit":edit,"enforced":matches!(p.attr("w:enforcement"),Some("1"|"true")));
    for k in ["hash", "salt"] {
        if let Some(v) = p.attr(&format!("w:{k}")) {
            out.insert(k.into(), json!(v));
        }
    }
    for (k, v) in [
        ("spinCount", "w:cryptSpinCount"),
        ("algorithmSid", "w:cryptAlgorithmSid"),
    ] {
        if let Some(i) = p.num(v).filter(|v| *v >= 0) {
            out.insert(k.into(), json!(i));
        }
    }
    Some(out)
}
fn read_hf_part(
    ctx: &Context,
    reference: Option<&Value>,
    kind: &str,
) -> Option<(String, bool, Option<String>)> {
    let target = ctx
        .rels
        .get(reference?.as_str()?)?
        .get("target")?
        .as_str()?;
    let xml = part(&ctx.parts, &resolve_part_target("word", target))?;
    let has_page = re!(r"<w:instrText[^>]*>[^<]*\bPAGE\b").is_match(xml);
    let cleaned =
        re!(r#"(?s)<w:fldChar w:fldCharType="separate"/>.*?<w:fldChar w:fldCharType="end"/>"#)
            .replace_all(xml, "");
    let cleaned = re!(r"<w:instrText[^>]*>[^<]*\bNUMPAGES\b[^<]*</w:instrText>")
        .replace_all(&cleaned, format!("<w:t>{TOTAL_PAGES_MARK}</w:t>"));
    let cleaned = re!(r"<w:instrText[^>]*>[^<]*\bPAGE\b[^<]*</w:instrText>")
        .replace_all(&cleaned, "<w:t>#</w:t>");
    let text = plain_text(&x::root(&cleaned).ok()?);
    let watermark = if kind == "header" {
        super::watermark::read_watermark_text(xml)
    } else {
        None
    };
    Some((text, has_page, watermark))
}
pub fn parse_docx(data: &[u8]) -> Result<ParsedDoc, String> {
    parse_package(data, false, true, true, false)
}
pub fn inspect_docx(data: &[u8], raw: bool, media: bool) -> Result<ParsedDoc, String> {
    parse_package(data, true, raw, media, false)
}
pub fn validate_docx(data: &[u8]) -> Result<ParsedDoc, String> {
    parse_package(data, true, false, false, true)
}
fn parse_package(
    data: &[u8],
    lean: bool,
    raw: bool,
    media: bool,
    validate: bool,
) -> Result<ParsedDoc, String> {
    let (mut parts, _) = read_parts(data, false).map_err(|e| {
        if e == "File is not a zip file" {
            "not a docx: invalid ZIP archive".into()
        } else {
            e
        }
    })?;
    super::package::normalize_xml(&mut parts)?;
    if validate {
        super::package::validate(&parts)?;
    }
    let xml = String::from_utf8(
        parts
            .shift_remove("word/document.xml")
            .ok_or("not a docx: missing word/document.xml")?,
    )
    .map_err(|e| e.to_string())?;
    roxmltree::Document::parse(&xml).map_err(|e| e.to_string())?;
    let doc = x::root(&xml)?;
    let body = doc
        .deep("w:body")
        .ok_or("document.xml has no <w:body> element")?;
    let scan = (!lean).then(|| super::scan::scan_node(body));
    let theme_xml = part(&parts, theme::THEME_PART_PATH);
    let theme_colors = theme_xml.and_then(theme::read_theme_colors);
    let theme_fonts = theme_xml.and_then(theme::read_theme_fonts);
    let (styles, doc_defaults) = part(&parts, "word/styles.xml")
        .map(parse_styles)
        .unwrap_or_default();
    let mut heading_style_ids = IndexMap::new();
    let mut list_paragraph_style_id = None;
    for (id, info) in &styles {
        if let Some(l) = info["headingLevel"].as_i64() {
            heading_style_ids.entry(l).or_insert_with(|| id.clone());
        }
        if list_paragraph_style_id.is_none() && id.eq_ignore_ascii_case("listparagraph") {
            list_paragraph_style_id = Some(id.clone())
        }
    }
    let rels = parse_rels(&parts, "word/_rels/document.xml.rels");
    let numbering = parse_numbering(&parts);
    let comments = parse_comments(&parts);
    let settings = xml_part(&parts, "word/settings.xml");
    let protection = settings.as_ref().and_then(parse_protection);
    let even_and_odd_headers = settings
        .as_ref()
        .and_then(|s| s.deep("w:evenAndOddHeaders"))
        .is_some_and(|s| !matches!(s.attr("w:val"), Some("0" | "false")));
    let notes = |kind: &str| {
        part(&parts, &format!("word/{kind}s.xml"))
            .map(|xml| parse_notes_xml(xml, kind))
            .transpose()
            .map(Option::unwrap_or_default)
    };
    let mut footnotes = notes("footnote")?;
    let mut endnotes = notes("endnote")?;
    let mut note_numbers = HashMap::new();
    for (kind, notes) in [("footnote", &mut footnotes), ("endnote", &mut endnotes)] {
        let mut order = HashMap::new();
        for anchor in body.all_except(
            &format!("w:{kind}Reference"),
            &["w:del", "w:moveFrom", "mc:Fallback"],
        ) {
            if let Some(id) = anchor.attr("w:id") {
                let num = order.len() + 1;
                order.entry(id).or_insert(num);
            }
        }
        notes.sort_by_key(|note| order.get(note.id.as_str()).copied().unwrap_or(usize::MAX));
        for (i, n) in notes.iter().enumerate() {
            note_numbers.insert(format!("{kind}:{}", n.id), i + 1);
        }
    }
    let sources = parts
        .keys()
        .filter(|s| re!(r"^customXml/item\d+\.xml$").is_match(s))
        .filter_map(|k| part(&parts, k))
        .find(|x| re!(r"<b:Sources[\s/>]").is_match(x))
        .map(super::sources::parse_sources_xml)
        .transpose()?
        .unwrap_or_default();
    let mut ctx = Context {
        parts,
        lean,
        media,
        raw,
        styles,
        rels,
        numbering,
        note_numbers,
        theme_colors,
        ..Default::default()
    };
    let (mut blocks, mut elements, mut group) = (Vec::new(), Vec::new(), 0);
    for n in body.tags() {
        let index = elements.len();
        append_blocks(
            &mut blocks,
            &mut elements,
            &mut group,
            index,
            n,
            &xml,
            &mut ctx,
        )
    }
    let mut references = JsonMap::new();
    let mut section_refs = Vec::new();
    for section in body.all_except("w:sectPr", &["w:sectPrChange", "w:pPrChange"]) {
        for (key, kind, subtype) in super::patch::HF_KEYS {
            let tag = format!("w:{kind}Reference");
            if let Some(node) = section
                .named(&tag)
                .find(|n| n.attr("w:type").unwrap_or("default") == subtype)
            {
                references.insert(key.into(), json!(node.attr("r:id")));
            };
        }
        section_refs.push(references.clone());
    }
    let header = read_hf_part(&ctx, references.get("header"), "header");
    let footer = read_hf_part(&ctx, references.get("footer"), "footer");
    let mut inks = vec![];
    for b in &blocks {
        let i = b.docx_index.unwrap_or_default() as usize;
        let raw_xml = b
            .original_xml
            .as_deref()
            .or_else(|| {
                xml.get(
                    elements[i]["start"].as_u64()? as usize..elements[i]["end"].as_u64()? as usize,
                )
            })
            .unwrap_or("");
        if !raw_xml.contains("necli-ink") {
            continue;
        }
        for mut ink in super::ink::find_ink_runs(raw_xml) {
            let url = ink
                .get("embedRId")
                .and_then(Value::as_str)
                .and_then(|id| media_data_url(&ctx, id, true));
            ink.remove("xml");
            ink.remove("embedRId");
            ink.insert("anchorIndex".into(), json!(b.docx_index));
            ink.insert("dataUrl".into(), json!(url));
            inks.push(ink)
        }
    }
    Ok(ParsedDoc {
        blocks,
        comments,
        footnotes,
        endnotes,
        sources,
        inks,
        protection,
        styles: ctx.styles,
        doc_defaults,
        heading_style_ids,
        list_paragraph_style_id,
        numbering: ctx.numbering,
        theme_fonts,
        theme_colors: ctx.theme_colors,
        watermark_text: header.as_ref().and_then(|v| v.2.clone()),
        header_text: header.map(|v| v.0),
        footer_has_page_number: footer.as_ref().is_some_and(|v| v.1),
        footer_text: footer.map(|v| v.0),
        title_pg: body.child("w:sectPr").is_some_and(|s| s.prop("w:titlePg")),
        even_and_odd_headers,
        internal: if let Some(scan) = scan {
            let mut internal =
                obj!("bodyInnerStart":scan.inner_start,"bodyInnerEnd":scan.inner_end);
            internal.insert("originalBytes".into(), Value::String(STANDARD.encode(data)));
            internal.insert("documentXml".into(), Value::String(xml));
            internal
        } else {
            JsonMap::new()
        },
        extras: if lean {
            obj!("sectionReferences":section_refs)
        } else {
            let mut extras = obj!("sectionReferences":section_refs);
            extras.insert("elements".into(), Value::Array(elements));
            extras.insert("chartParts".into(), Value::Object(ctx.chart_parts));
            extras
        },
    })
}
