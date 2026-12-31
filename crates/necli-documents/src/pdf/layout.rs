use super::{
    preview::{bounds, OcrWord},
    render::Options,
    tables,
};
use hayro::{
    hayro_interpret::{
        font::{Glyph, GlyphRun},
        hayro_cmap::BfString,
        DrawMode, DrawProps, Paint,
    },
    kurbo::{Affine, BezPath, PathSeg, Rect, Shape},
};
use regex::{Regex, RegexBuilder};
use serde_json::{json, Value};
use std::{collections::HashMap, rc::Rc, sync::LazyLock};
use unicode_segmentation::UnicodeSegmentation;

#[derive(Default)]
pub(super) struct PdfPage {
    glyphs: Vec<Letter>,
    fonts: HashMap<u128, Rc<Font>>,
    edges: tables::Edges,
    hidden: bool,
    missing: usize,
    clipped: usize,
    limited: bool,
    last_fill: Option<(usize, usize, [f64; 6])>,
}

#[derive(Clone)]
struct Font {
    name: String,
    ascent: f64,
    descent: f64,
    bold: bool,
    italic: bool,
}

static STANDARD: LazyLock<HashMap<u128, Font>> = LazyLock::new(|| {
    use hayro_font::{FontCache, FontGlyph, StandardFont::*};
    let cache = FontCache::new();
    let settings = hayro::hayro_interpret::InterpreterSettings::default();
    [
        (Courier, 0.932, -0.317),
        (CourierBold, 1.007, -0.393),
        (CourierOblique, 0.92, -0.317),
        (CourierBoldOblique, 0.997, -0.393),
        (Helvetica, 1.075, -0.299),
        (HelveticaBold, 1.07, -0.307),
        (HelveticaOblique, 1.07, -0.284),
        (HelveticaBoldOblique, 1.073, -0.309),
        (TimesRoman, 1.053, -0.281),
        (TimesBold, 1.044, -0.341),
        (TimesItalic, 0.951, -0.27),
        (TimesBoldItalic, 0.972, -0.324),
        (Symbol, 1.01, -0.293),
        (ZapfDingBats, 0.819, -0.144),
    ]
    .into_iter()
    .filter_map(|(standard, ascent, descent)| {
        let font = cache.standard_font(standard, &settings.font_resolver)?;
        let code = font.read_code(b"A", 0);
        let FontGlyph::Outline(glyph) = font.glyph(font.map_code(code), code) else {
            return None;
        };
        let name = standard.postscript_name();
        Some((
            glyph.identifier().font_key(),
            Font {
                name: name.into(),
                ascent,
                descent,
                bold: name.contains("Bold"),
                italic: name.contains("Italic") || name.contains("Oblique"),
            },
        ))
    })
    .collect()
});

impl Font {
    fn from(g: &Glyph<'_>) -> Self {
        let data = match g {
            Glyph::Outline(o) => {
                let data = o.font_data();
                if data.is_none() {
                    if let Some(font) = STANDARD.get(&o.identifier().font_key()) {
                        return font.clone();
                    }
                }
                data
            }
            _ => None,
        };
        let face = data
            .as_ref()
            .and_then(|d| ttf_parser::Face::parse(d.data.as_ref().as_ref(), 0).ok());
        let name = data
            .as_ref()
            .and_then(|d| d.postscript_name.clone())
            .or_else(|| {
                face.as_ref().and_then(|f| {
                    f.names()
                        .into_iter()
                        .find(|n| n.name_id == ttf_parser::name_id::POST_SCRIPT_NAME)
                        .and_then(|n| n.to_string())
                })
            })
            .unwrap_or_else(|| {
                match g {
                    Glyph::Type3(_) => "Type3",
                    _ => "Unknown",
                }
                .to_owned()
            });
        let (ascent, descent) = face
            .as_ref()
            .map(|f| {
                let scale = f64::from(f.units_per_em());
                (
                    f64::from(f.ascender()) / scale,
                    f64::from(f.descender()) / scale,
                )
            })
            .filter(|(a, d)| *a > 0. && *d <= 0. && a - d <= 4.)
            .unwrap_or((0.93, -0.25));
        let bold = data
            .as_ref()
            .and_then(|d| d.weight)
            .is_some_and(|w| w >= 600)
            || face.as_ref().is_some_and(|f| f.is_bold());
        let italic = data.as_ref().is_some_and(|d| d.is_italic);
        Self {
            name,
            ascent,
            descent,
            bold,
            italic,
        }
    }
}

struct Letter {
    rect: Rect,
    x: f64,
    y: f64,
    end: f64,
    angle: i16,
    size: f64,
    text: String,
    font: Rc<Font>,
    color: [u8; 4],
    hidden: bool,
}

pub(super) struct Line<'a> {
    glyphs: Vec<&'a Letter>,
    pub rect: Rect,
    pub text: String,
    pub size: f64,
    pub angle: i16,
    pub bold: bool,
    pub hidden: bool,
    pub table: Option<usize>,
}

fn logical(text: &str) -> String {
    if !text.chars().any(|c| {
        matches!(
            unicode_bidi::bidi_class(c),
            unicode_bidi::BidiClass::R | unicode_bidi::BidiClass::AL
        )
    }) {
        return text.to_owned();
    }
    let graphemes: Vec<_> = text.grapheme_indices(true).collect();
    let info = unicode_bidi::BidiInfo::new(text, None);
    let levels: Vec<_> = graphemes.iter().map(|(i, _)| info.levels[*i]).collect();
    unicode_bidi::BidiInfo::reorder_visual(&levels)
        .into_iter()
        .map(|i| graphemes[i].1)
        .collect()
}

fn space(a: &Letter, b: &Letter) -> bool {
    b.x - a.end > 0.14 * a.size.min(b.size)
        && !a.text.ends_with(char::is_whitespace)
        && !b.text.starts_with(char::is_whitespace)
}

impl<'a> Line<'a> {
    fn from(glyphs: &[&'a Letter]) -> Option<Self> {
        let start = glyphs.iter().position(|g| !g.text.trim().is_empty())?;
        let end = glyphs.iter().rposition(|g| !g.text.trim().is_empty())?;
        let glyphs = &glyphs[start..=end];
        let first = glyphs[0];
        let mut rect = first.rect;
        let mut text = String::new();
        let mut prev = first;
        for &g in glyphs {
            if space(prev, g) {
                text.push(' ')
            }
            rect = rect.union(g.rect);
            text.push_str(&g.text);
            prev = g;
        }
        Some(Self {
            rect,
            text: logical(&text),
            size: first.size,
            angle: first.angle,
            bold: first.font.bold,
            hidden: first.hidden,
            glyphs: glyphs.to_vec(),
            table: None,
        })
    }
    fn description(&self) -> Value {
        let mut spans = Vec::new();
        let mut rest = self.glyphs.as_slice();
        while let Some(&first) = rest.first() {
            let n = rest
                .iter()
                .take_while(|g| {
                    Rc::ptr_eq(&g.font, &first.font)
                        && g.color == first.color
                        && (g.size - first.size).abs() < 0.01
                })
                .count();
            let group = &rest[..n];
            let rect = group.iter().fold(first.rect, |r, g| r.union(g.rect));
            let glyphs: Vec<_> = group
                .iter()
                .map(|g| json!({"text":g.text,"bbox":bounds(g.rect)}))
                .collect();
            spans.push(json!({"font":first.font.name,"size":first.size as f32,"bold":first.font.bold,"italic":first.font.italic,"rgba":first.color,"bbox":bounds(rect),"glyphs":glyphs}));
            rest = &rest[n..];
        }
        json!({"text":self.text,"angle":self.angle,"bbox":bounds(self.rect),"hidden":self.hidden,"spans":spans})
    }
}

pub(super) struct Query {
    glyphs: Regex,
    words: Regex,
}

impl Query {
    pub fn new(term: &str) -> Result<Self, String> {
        let literal = |s: &str| {
            RegexBuilder::new(&regex::escape(s))
                .case_insensitive(true)
                .build()
                .map_err(|e| e.to_string())
        };
        let words = literal(term)?;
        let visual = logical(term);
        let glyphs = if visual == term {
            words.clone()
        } else {
            literal(&visual)?
        };
        Ok(Self { glyphs, words })
    }
}

impl PdfPage {
    pub fn new(hidden: bool) -> Self {
        Self {
            hidden,
            ..Default::default()
        }
    }
    pub fn path(&mut self, path: &BezPath, props: DrawProps<'_>, mode: &DrawMode, clip: Rect) {
        if matches!(mode, DrawMode::Fill(_)) {
            let rect = props.transform.transform_rect_bbox(path.bounding_box());
            if rect.width().min(rect.height()) > 2.5 {
                return;
            }
        }
        for seg in path.segments() {
            if let PathSeg::Line(line) = seg {
                let a = props.transform * line.p0;
                let b = props.transform * line.p1;
                if !self.edges.push(a, b, clip) {
                    self.limited = true;
                    break;
                }
            }
        }
    }
    pub fn glyphs(
        &mut self,
        run: &GlyphRun<'_, '_>,
        props: DrawProps<'_>,
        mode: &DrawMode,
        hidden: bool,
        clip: Rect,
    ) -> bool {
        if (hidden && !self.hidden) || run.glyphs().is_empty() {
            return false;
        }
        let key = (
            run.glyphs().as_ptr() as usize,
            run.glyphs().len(),
            (props.transform * run.glyphs()[0].transform()).as_coeffs(),
        );
        if matches!(mode, DrawMode::Stroke(_)) && self.last_fill.take() == Some(key) {
            return false;
        }
        self.last_fill = matches!(mode, DrawMode::Fill(_)).then_some(key);
        let color = match &props.paint {
            Paint::Color(c) => c.to_rgba().to_rgba8(),
            _ => [0, 0, 0, 255],
        };
        let mut visible = false;
        for glyph in run.glyphs() {
            if self.glyphs.len() >= 100_000 {
                self.limited = true;
                break;
            }
            let text = match glyph.as_unicode() {
                Some(BfString::Char(c)) => c.to_string(),
                Some(BfString::String(s)) => s,
                None => {
                    self.missing += 1;
                    "�".into()
                }
            };
            let (id, advance) = match &**glyph {
                Glyph::Outline(g) => (g.identifier().font_key(), g.advance_width()),
                Glyph::Type3(g) => (0, g.advance_width()),
            };
            let font = self
                .fonts
                .entry(id)
                .or_insert_with(|| Rc::new(Font::from(glyph)))
                .clone();
            let t = props.transform * glyph.transform();
            let [a, b, c, d, px, py] = t.as_coeffs();
            let size = 1000. * c.hypot(d);
            if !(size > 0. && size.is_finite() && t.is_finite()) {
                continue;
            }
            let advance = f64::from(advance.unwrap_or(500.));
            let rect = t.transform_rect_bbox(Rect::new(
                0.,
                1000. * font.descent,
                advance.max(1.),
                1000. * font.ascent,
            ));
            if rect.intersect(clip).area() <= 0. {
                if !hidden && !text.trim().is_empty() {
                    self.clipped += 1
                }
                continue;
            }
            let angle = b.atan2(a);
            let origin = Affine::rotate(-angle) * hayro::kurbo::Point::new(px, py);
            visible |= !hidden && !text.trim().is_empty();
            self.glyphs.push(Letter {
                rect,
                x: origin.x,
                y: origin.y,
                end: origin.x + a.hypot(b) * advance,
                angle: angle.to_degrees().round() as i16,
                size,
                text,
                font,
                color,
                hidden,
            });
        }
        visible
    }
    fn lines(&mut self) -> Vec<Line<'_>> {
        self.glyphs.sort_by(|a, b| {
            (a.hidden, a.angle)
                .cmp(&(b.hidden, b.angle))
                .then(a.y.total_cmp(&b.y))
                .then(a.x.total_cmp(&b.x))
        });
        let mut lines = Vec::new();
        let mut rest = self.glyphs.as_slice();
        while let Some(first) = rest.first() {
            let n = rest
                .iter()
                .take_while(|g| {
                    g.hidden == first.hidden
                        && g.angle == first.angle
                        && g.y - first.y <= (first.size.max(g.size) * 0.32).max(0.5)
                })
                .count()
                .max(1);
            let mut row: Vec<_> = rest[..n].iter().collect();
            row.sort_by(|a, b| a.x.total_cmp(&b.x));
            let mut start = 0;
            for i in 1..=row.len() {
                if i == row.len()
                    || row[i].x - row[i - 1].end > row[i].size.min(row[i - 1].size) * 1.25
                {
                    if let Some(line) = Line::from(&row[start..i]) {
                        lines.push(line)
                    }
                    start = i;
                }
            }
            rest = &rest[n..];
        }
        lines
    }
    pub fn finish(mut self, opts: &Options<'_>, query: Option<&Query>) -> ExtractedPage {
        let mut page = ExtractedPage::default();
        if self.limited {
            page.warnings
                .push("Page exceeded the glyph or vector layout budget".into())
        }
        if self.missing > 0 {
            page.warnings
                .push(format!("{} glyphs without Unicode mapping", self.missing))
        }
        if self.clipped > 0 {
            page.warnings
                .push(format!("{} glyphs outside the visible area", self.clipped))
        }
        let edges = std::mem::take(&mut self.edges);
        let mut lines = self.lines();
        if !opts.matches_only {
            edges.detect(&mut lines, &mut page);
        }
        let mut groups = Vec::<Vec<usize>>::new();
        for (i, line) in lines.iter().enumerate() {
            let prev = groups.iter_mut().rev().take(16).find(|group| {
                let last = &lines[*group.last().unwrap()];
                if line.table.is_some()
                    || line.angle != last.angle
                    || line.hidden != last.hidden
                    || line.table != last.table
                {
                    return false;
                }
                let gap = line.glyphs[0].y - last.glyphs[0].y;
                gap > 0.
                    && gap < 2.1 * line.size.max(last.size)
                    && (line.glyphs[0].x - last.glyphs[0].x).abs() < line.size * 2.
            });
            if let Some(g) = prev {
                g.push(i)
            } else {
                groups.push(vec![i])
            }
        }
        let mixed = lines.iter().any(|l| l.angle != lines[0].angle);
        if mixed {
            groups.sort_by(|a, b| lines[a[0]].rect.y0.total_cmp(&lines[b[0]].rect.y0));
        }
        if opts.details {
            for group in &groups {
                let rect = group
                    .iter()
                    .map(|&i| lines[i].rect)
                    .reduce(|a, b| a.union(b))
                    .unwrap();
                page.blocks.push(json!({"bbox":bounds(rect),"lines":group.iter().map(|&i|lines[i].description()).collect::<Vec<_>>()}));
            }
        }
        let mut order: Vec<_> = groups.into_iter().flatten().collect();
        if opts.physical {
            order.sort_by(|&a, &b| {
                lines[a]
                    .rect
                    .y0
                    .total_cmp(&lines[b].rect.y0)
                    .then(lines[a].rect.x0.total_cmp(&lines[b].rect.x0))
            })
        }
        let mut prev: Option<&Line> = None;
        let mut emitted = vec![false; page.tables.len()];
        for i in order {
            let line = &lines[i];
            if let Some(q) = query {
                let mut prev = line.glyphs[0];
                let parts = line.glyphs.iter().map(|&g| {
                    let gap = space(prev, g);
                    prev = g;
                    (g.text.as_str(), g.rect, gap, 100.)
                });
                page.search(&q.glyphs, parts, line.angle, line.hidden, None);
            }
            if opts.matches_only {
                continue;
            }
            if line.hidden {
                page.hidden.push(line.text.clone());
                continue;
            }
            let sep = match prev {
                None => "",
                Some(p)
                    if p.angle == line.angle && (line.glyphs[0].y - p.glyphs[0].y).abs() < 0.5 =>
                {
                    "  "
                }
                Some(p)
                    if p.angle == line.angle
                        && line.glyphs[0].y - p.glyphs[0].y
                            > 1.5
                                * (line.glyphs[0].font.ascent - line.glyphs[0].font.descent)
                                * line.size =>
                {
                    "\n\n"
                }
                _ => "\n",
            };
            page.text.push_str(sep);
            page.text.push_str(&line.text);
            if let Some(idx) = line.table {
                if !emitted[idx] {
                    page.fragments.push(Fragment::Table(idx));
                    emitted[idx] = true;
                }
            } else if let Some(Fragment::Text(s)) = page.fragments.last_mut() {
                s.push_str(sep);
                s.push_str(&line.text)
            } else {
                page.fragments.push(Fragment::Text(line.text.clone()))
            }
            prev = Some(line);
        }
        page
    }
}

pub(super) enum Fragment {
    Text(String),
    Table(usize),
}

#[derive(Default)]
pub(super) struct ExtractedPage {
    pub text: String,
    pub tables: Vec<Vec<Vec<String>>>,
    pub table_info: Vec<Value>,
    pub blocks: Vec<Value>,
    pub hits: Vec<Value>,
    pub(super) truncated: bool,
    pub hidden: Vec<String>,
    pub warnings: Vec<String>,
    pub scan: bool,
    pub ocr: Vec<Value>,
    pub(super) fragments: Vec<Fragment>,
}

impl ExtractedPage {
    fn search<'a>(
        &mut self,
        pattern: &Regex,
        parts: impl Iterator<Item = (&'a str, Rect, bool, f32)>,
        angle: i16,
        hidden: bool,
        ocr_line: Option<&str>,
    ) {
        if self.truncated {
            return;
        }
        let mut text = String::new();
        let mut boxes = Vec::new();
        for (part, rect, gap, confidence) in parts {
            if part.is_empty() {
                continue;
            }
            boxes.push((text.len(), rect, confidence));
            if gap && !text.is_empty() {
                text.push(' ');
            }
            text.push_str(part);
        }
        for m in pattern.find_iter(&text).filter(|m| !m.is_empty()) {
            if self.hits.len() == 4096 {
                self.warnings
                    .push("Search limited to 4096 matches per page".into());
                self.truncated = true;
                return;
            }
            let start = boxes.partition_point(|b| b.0 <= m.start()) - 1;
            let end = boxes.partition_point(|b| b.0 < m.end());
            let selected = &boxes[start..end];
            let rect = selected.iter().fold(selected[0].1, |r, b| r.union(b.1));
            let hit = if let Some(line) = ocr_line {
                let confidence = selected.iter().map(|b| b.2).fold(100., f32::min);
                json!({"text":m.as_str(),"bbox":bounds(rect),"confidence":confidence,"line":line})
            } else {
                json!({"text":logical(m.as_str()),"bbox":bounds(rect),"angle":angle,"hidden":hidden})
            };
            self.hits.push(hit);
        }
    }

    pub fn add_ocr(&mut self, words: Vec<OcrWord>, query: Option<&Query>, matches_only: bool) {
        let use_text = !matches_only && self.text.is_empty();
        for line in words.chunk_by(|a, b| a.line == b.line) {
            if let Some(q) = query {
                let parts = line
                    .iter()
                    .map(|w| (w.text.as_str(), w.rect, true, w.confidence));
                self.search(&q.words, parts, 0, false, Some(&line[0].line));
            }
            if use_text {
                for (i, word) in line.iter().enumerate() {
                    if !self.text.is_empty() {
                        self.text.push(if i == 0 { '\n' } else { ' ' });
                    }
                    self.text.push_str(&word.text);
                }
            }
        }
        if !matches_only {
            self.ocr = words.into_iter().map(|w| json!({"text":w.text,"bbox":bounds(w.rect),"confidence":w.confidence,"line":w.line})).collect();
        }
    }
}

pub fn read(path: &std::path::Path) -> Result<String, String> {
    Ok(read_window(path, 0, usize::MAX, usize::MAX)?.text)
}

pub struct ReadWindow {
    pub text: String,
    pub skipped: usize,
    pub more: bool,
}

pub fn read_window(
    path: &std::path::Path,
    offset: usize,
    limit: usize,
    max_chars: usize,
) -> Result<ReadWindow, String> {
    let reader = super::render::Reader::open(path)?;
    let metadata = super::metadata(&reader.doc);
    let mut header = vec![format!("pages: {}", reader.ids.len())];
    for key in ["title", "author"] {
        if let Some(text) = metadata[key]
            .as_str()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            header.push(format!("{key}: {text}"));
        }
    }
    let mut out = format!("[PDF · {}]", header.join(" · "));
    let mut count = 0;
    let mut chars = 0;
    let mut skipped = 0;
    let mut more = false;
    let mut from = 0;
    reader.visit(
        None,
        &Options {
            text: true,
            ..Default::default()
        },
        |number, _, _, mut page| {
            if number == 1 {
                out.push('\n');
            }
            out.push_str(&format!("\n## Page {number}"));
            for fragment in page.fragments {
                out.push_str("\n\n");
                match fragment {
                    Fragment::Text(s) => out.push_str(&s),
                    Fragment::Table(i) => {
                        out.push_str(&format!("### Table {number}.{}\n", i + 1));
                        let mut rows = std::mem::take(&mut page.tables[i]);
                        for cell in rows.iter_mut().flatten() {
                            if cell.contains(['\\', '|', '\n']) {
                                *cell = cell
                                    .replace('\\', "\\\\")
                                    .replace('|', "\\|")
                                    .replace('\n', "<br>");
                            }
                        }
                        if page.table_info[i]["header"] == false {
                            rows.insert(0, vec![String::new(); rows[0].len()]);
                        }
                        out.push_str(&crate::rows_to_markdown(rows));
                    }
                }
            }
            if page.scan {
                out.push_str("\n\n[Likely scan. Use PDF extraction with OCR]");
            }
            for warning in page.warnings {
                out.push_str(&format!("\n\n[PDF: {warning}]"))
            }
            let last = number as usize == reader.ids.len();
            if !last {
                out.push('\n');
            }
            necli_application::lines::visit_lines(&out[from..], false, |line| {
                count += 1;
                if count > offset {
                    chars += line.chars().count();
                }
                true
            });
            if count <= offset {
                skipped = count;
                out.clear();
            }
            from = out.len();
            more = !last && (count > offset.saturating_add(limit) || chars > max_chars);
            Ok(!more)
        },
    )?;
    Ok(ReadWindow {
        text: out,
        skipped,
        more,
    })
}
