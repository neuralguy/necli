use crate::FONTS;
use krilla::{
    geom::Point,
    surface::Surface,
    text::{Font, GlyphId, KrillaGlyph},
};
use resvg::usvg::fontdb::{Family, Query, Style, Weight, ID};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::HashMap, path::PathBuf, rc::Rc};
use unicode_script::{Script, UnicodeScript};
use unicode_segmentation::UnicodeSegmentation;

#[derive(Clone, Deserialize, Default)]
#[serde(default, rename_all = "camelCase")]
pub(super) struct Format {
    pub font: Option<String>,
    pub font_path: Option<PathBuf>,
    pub size: Option<f32>,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub strike: bool,
    pub script: Option<String>,
    pub color: Option<String>,
    pub opacity: Option<f32>,
    pub link: Option<String>,
    pub target: Option<usize>,
}
impl Format {
    fn size(&self) -> f32 {
        self.size.unwrap_or(12.) * if self.script.is_some() { 0.7 } else { 1. }
    }
    fn shift(&self) -> f32 {
        match self.script.as_deref() {
            Some("super") => -self.size() * 0.55,
            Some("sub") => self.size() * 0.25,
            _ => 0.,
        }
    }
}

struct Face {
    data: krilla::Data,
    index: u32,
    font: Font,
    asc: f32,
    desc: f32,
}
impl Face {
    fn new(data: krilla::Data, index: u32) -> Result<Self, String> {
        let font = Font::new(data.clone(), index).ok_or("Cannot embed font")?;
        let face = ttf_parser::Face::parse(data.as_ref(), index).map_err(|e| e.to_string())?;
        let asc = f32::from(face.ascender()) / font.units_per_em();
        let desc = -f32::from(face.descender()) / font.units_per_em();
        Ok(Self {
            data,
            index,
            font,
            asc,
            desc,
        })
    }
    fn supports(&self, text: &str) -> bool {
        ttf_parser::Face::parse(self.data.as_ref(), self.index).is_ok_and(|f| {
            text.chars().all(|c| {
                matches!(c, '\u{200c}' | '\u{200d}' | '\u{fe0e}' | '\u{fe0f}')
                    || f.glyph_index(c).is_some()
            })
        })
    }
}

#[derive(Default)]
pub(super) struct Fonts {
    system: HashMap<ID, Rc<Face>>,
    custom: HashMap<PathBuf, Rc<Face>>,
    coverage: HashMap<(usize, String), Rc<Face>>,
    pub warnings: Vec<String>,
}
impl Fonts {
    fn system(&mut self, id: ID) -> Result<Rc<Face>, String> {
        if let Some(face) = self.system.get(&id) {
            return Ok(face.clone());
        }
        let face = Rc::new(
            FONTS
                .with_face_data(id, |bytes, index| Face::new(bytes.to_vec().into(), index))
                .ok_or("Cannot read font")??,
        );
        self.system.insert(id, face.clone());
        Ok(face)
    }
    fn primary(&mut self, style: &Format) -> Result<Rc<Face>, String> {
        if let Some(path) = &style.font_path {
            if let Some(face) = self.custom.get(path) {
                return Ok(face.clone());
            }
            let data = super::create::asset(path)?;
            let face = Rc::new(Face::new(data.into(), 0)?);
            self.custom.insert(path.clone(), face.clone());
            return Ok(face);
        }
        let family = style
            .font
            .as_deref()
            .map(Family::Name)
            .unwrap_or(Family::SansSerif);
        let query = Query {
            families: &[family],
            weight: if style.bold {
                Weight::BOLD
            } else {
                Weight::NORMAL
            },
            style: if style.italic {
                Style::Italic
            } else {
                Style::Normal
            },
            ..Default::default()
        };
        let id = FONTS.query(&query).ok_or_else(|| {
            format!(
                "Font not available: {}",
                style.font.as_deref().unwrap_or("sans-serif")
            )
        })?;
        self.system(id)
    }
    fn choose(
        &mut self,
        primary: &Rc<Face>,
        cluster: &str,
        style: &Format,
    ) -> Result<Rc<Face>, String> {
        let key = (Rc::as_ptr(primary) as usize, cluster.to_string());
        if let Some(found) = self.coverage.get(&key) {
            return Ok(found.clone());
        }
        let face = if primary.supports(cluster) {
            primary.clone()
        } else {
            let preferred = [
                "DejaVu Sans",
                "Noto Sans",
                "Liberation Sans",
                "Noto Sans Arabic",
                "Noto Sans CJK SC",
                "Noto Sans Symbols 2",
                "Segoe UI Symbol",
            ];
            let mut candidates = FONTS
                .faces()
                .map(|f| {
                    let rank = preferred
                        .iter()
                        .position(|name| f.families.iter().any(|(s, _)| s == name))
                        .unwrap_or(preferred.len());
                    (
                        (
                            rank,
                            (f.weight.0 >= 600) != style.bold,
                            (f.style == Style::Italic) != style.italic,
                            &f.post_script_name,
                        ),
                        f.id,
                    )
                })
                .collect::<Vec<_>>();
            candidates.sort_by_key(|c| c.0);
            let mut found = None;
            for (_, id) in candidates {
                if FONTS.with_face_data(id, |data, index| {
                    ttf_parser::Face::parse(data, index).is_ok_and(|f| {
                        cluster.chars().all(|c| {
                            f.glyph_index(c).is_some() || matches!(c, '\u{200d}' | '\u{fe0f}')
                        })
                    })
                }) == Some(true)
                {
                    if let Ok(face) = self.system(id) {
                        found = Some(face);
                        break;
                    }
                }
            }
            let face = found.ok_or_else(|| {
                format!(
                    "No available font for {cluster:?} ({})",
                    cluster
                        .chars()
                        .map(|c| format!("U+{:04X}", c as u32))
                        .collect::<Vec<_>>()
                        .join(" ")
                )
            })?;
            if self.warnings.len() < 16 {
                self.warnings.push(format!("Font fallback for {cluster:?}"))
            }
            face
        };
        self.coverage.insert(key, face.clone());
        Ok(face)
    }
}

#[derive(Clone)]
struct Piece {
    text: String,
    face: Rc<Face>,
    style: Rc<Format>,
    level: unicode_bidi::Level,
    script: Script,
    glyphs: Vec<KrillaGlyph>,
    width: f32,
}
impl Piece {
    fn shape(&mut self) -> Result<(), String> {
        let face = rustybuzz::Face::from_slice(self.face.data.as_ref(), self.face.index)
            .ok_or("Cannot shape font")?;
        let mut buf = rustybuzz::UnicodeBuffer::new();
        buf.push_str(&self.text);
        buf.set_direction(if self.level.is_rtl() {
            rustybuzz::Direction::RightToLeft
        } else {
            rustybuzz::Direction::LeftToRight
        });
        buf.guess_segment_properties();
        let shaped = rustybuzz::shape(&face, &[], buf);
        let mut stops = shaped
            .glyph_infos()
            .iter()
            .map(|g| g.cluster as usize)
            .collect::<Vec<_>>();
        stops.push(self.text.len());
        stops.sort_unstable();
        stops.dedup();
        let em = self.face.font.units_per_em();
        self.width = 0.;
        self.glyphs.clear();
        for (g, p) in shaped.glyph_infos().iter().zip(shaped.glyph_positions()) {
            let start = g.cluster as usize;
            let end = stops[stops.partition_point(|&v| v <= start)];
            if g.glyph_id == 0 {
                return Err(format!("Missing glyph for {:?}", &self.text[start..end]));
            }
            let advance = p.x_advance as f32 / em;
            self.width += advance * self.style.size();
            self.glyphs.push(KrillaGlyph::new(
                GlyphId::new(g.glyph_id),
                advance,
                p.x_offset as f32 / em,
                p.y_offset as f32 / em,
                p.y_advance as f32 / em,
                start..end,
                None,
            ));
        }
        Ok(())
    }
    fn split(&self, limit: f32) -> Result<Vec<Self>, String> {
        let mut out = Vec::new();
        let mut part = self.clone();
        part.text.clear();
        part.glyphs.clear();
        let mut width = 0.;
        let mut advances = HashMap::<usize, f32>::new();
        for g in &self.glyphs {
            *advances.entry(g.text_range.start).or_default() += g.x_advance * self.style.size()
        }
        for (i, c) in self.text.grapheme_indices(true) {
            let w = advances.get(&i).copied().unwrap_or_default();
            if width + w > limit + 0.001 && !part.text.is_empty() {
                part.shape()?;
                out.push(part.clone());
                part.text.clear();
                width = 0.;
            }
            part.text.push_str(c);
            width += w;
        }
        if !part.text.is_empty() {
            part.shape()?;
            out.push(part);
        }
        Ok(out)
    }
}

#[derive(Clone, Default)]
pub(super) struct Line {
    pieces: Vec<Piece>,
    pub width: f32,
    pub ascent: f32,
    pub descent: f32,
    pub advance: f32,
    pub offset: f32,
}
impl Line {
    pub fn height(&self) -> f32 {
        self.ascent + self.descent
    }
    pub fn draw(
        &self,
        surface: &mut Surface<'_>,
        x: f32,
        y: f32,
        links: &mut Vec<Link>,
    ) -> Result<(), String> {
        let mut x = x + self.offset;
        for p in &self.pieces {
            let style = &p.style;
            let size = style.size();
            let y = y + style.shift();
            surface.set_fill(Some(super::create::paint(
                style.color.as_deref(),
                style.opacity,
            )?));
            surface.set_stroke(None);
            surface.draw_glyphs(
                Point::from_xy(x, y),
                &p.glyphs,
                p.face.font.clone(),
                &p.text,
                size,
                false,
            );
            for (enabled, dy) in [(style.underline, 0.11), (style.strike, -0.29)] {
                if enabled && p.width > 0. {
                    surface.draw_path(&super::create::rectangle(
                        x,
                        y + dy * size,
                        p.width,
                        size * 0.055,
                    )?);
                }
            }
            if (style.link.is_some() || style.target.is_some()) && p.width > 0. {
                let rect = hayro::kurbo::Rect::new(
                    x.into(),
                    (y - p.face.asc * size).into(),
                    (x + p.width).into(),
                    (y + p.face.desc * size).into(),
                );
                if let Some(last) = links.last_mut().filter(|l| {
                    l.uri == style.link
                        && l.page == style.target
                        && (l.rect.x1 - rect.x0).abs() < 0.1
                        && (l.rect.y0 - rect.y0).abs() < 0.1
                }) {
                    last.rect = last.rect.union(rect)
                } else {
                    links.push(Link {
                        rect,
                        uri: style.link.clone(),
                        page: style.target,
                    })
                }
            }
            x += p.width;
        }
        Ok(())
    }
}
pub(super) struct Link {
    pub rect: hayro::kurbo::Rect,
    pub uri: Option<String>,
    pub page: Option<usize>,
}

pub(super) fn expand(text: &str, number: usize, total: usize) -> String {
    let mut out = String::new();
    let mut rest = text;
    while let Some(i) = rest.find('{') {
        out.push_str(&rest[..i]);
        rest = &rest[i..];
        if let Some(s) = rest.strip_prefix("{{page}}") {
            out.push_str("{page}");
            rest = s;
        } else if let Some(s) = rest.strip_prefix("{{pages}}") {
            out.push_str("{pages}");
            rest = s;
        } else if let Some(s) = rest.strip_prefix("{page}") {
            out.push_str(&number.to_string());
            rest = s;
        } else if let Some(s) = rest.strip_prefix("{pages}") {
            out.push_str(&total.to_string());
            rest = s;
        } else {
            out.push('{');
            rest = &rest[1..];
        }
    }
    out.push_str(rest);
    out
}

pub(super) fn num(v: &Value, key: &str, default: f32) -> f32 {
    v[key].as_f64().map_or(default, |n| n as f32)
}
pub(super) fn merged(base: &Value, style: &Value) -> Value {
    let mut result = base.clone();
    if let (Some(a), Some(b)) = (result.as_object_mut(), style.as_object()) {
        a.extend(b.clone())
    }
    result
}

struct Wrapper<'a> {
    width: f32,
    style: &'a Value,
    lines: Vec<Line>,
    current: Line,
    spaces: Vec<Piece>,
    space_width: f32,
    first: bool,
    base_size: f32,
}
impl Wrapper<'_> {
    fn indent(&self) -> f32 {
        if self.first {
            num(self.style, "indent", 0.)
        } else {
            0.
        }
    }
    fn flush(&mut self, last: bool) {
        let mut line = std::mem::take(&mut self.current);
        self.spaces.clear();
        self.space_width = 0.;
        let indent = self.indent();
        let extra = (self.width - line.width - indent).max(0.);
        line.offset = indent
            + match self.style["align"].as_str() {
                Some("right") => extra,
                Some("center") => extra * 0.5,
                _ => 0.,
            };
        if self.style["align"] == "justify" && !last {
            let n = line.pieces.iter().filter(|p| p.text == " ").count();
            if n > 0 {
                for p in &mut line.pieces {
                    if p.text == " " {
                        p.width += extra / n as f32
                    }
                }
                line.width += extra;
            }
        }
        let levels: Vec<_> = line.pieces.iter().map(|p| p.level).collect();
        if levels.iter().any(|l| l.is_rtl()) {
            let mut slots: Vec<_> = line.pieces.drain(..).map(Some).collect();
            line.pieces = unicode_bidi::BidiInfo::reorder_visual(&levels)
                .into_iter()
                .map(|i| slots[i].take().unwrap())
                .collect();
        }
        for p in &line.pieces {
            line.ascent = line
                .ascent
                .max(p.face.asc * p.style.size() - p.style.shift());
            line.descent = line
                .descent
                .max(p.face.desc * p.style.size() + p.style.shift());
        }
        if line.height() <= 0. {
            line.ascent = self.base_size * 0.8;
            line.descent = self.base_size * 0.2;
        }
        line.advance = line.height() * num(self.style, "lineSpacing", 1.1);
        if last {
            line.advance += num(self.style, "paragraphSpacing", 0.)
        }
        self.lines.push(line);
        self.first = last;
    }
    fn word(&mut self, word: Vec<Piece>) -> Result<(), String> {
        let width = word.iter().map(|p| p.width).sum::<f32>();
        let spaces = std::mem::take(&mut self.space_width);
        if !self.current.pieces.is_empty()
            && self.current.width + spaces + width + self.indent() > self.width + 0.001
        {
            self.flush(false);
        }
        if !self.spaces.is_empty() && width + spaces + self.indent() <= self.width + 0.001 {
            self.current.width += spaces;
            self.current.pieces.append(&mut self.spaces);
        }
        self.spaces.clear();
        for p in word {
            let limit = self.width - self.indent();
            let parts = if p.width > limit + 0.001 {
                p.split(limit)?
            } else {
                vec![p]
            };
            for part in parts {
                if self.current.width + part.width + self.indent() > self.width + 0.001
                    && !self.current.pieces.is_empty()
                {
                    self.flush(false);
                }
                self.current.width += part.width;
                self.current.pieces.push(part);
            }
        }
        Ok(())
    }
}

pub(super) fn layout(
    fonts: &mut Fonts,
    v: &Value,
    width: f32,
    number: usize,
    total: usize,
) -> Result<Vec<Line>, String> {
    if width <= num(v, "indent", 0.) {
        return Err("Text width must exceed the first-line indent".into());
    }
    let mut full = String::new();
    let mut styles = Vec::new();
    let mut base = v.clone();
    base.as_object_mut().unwrap().remove("runs");
    let runs = if let Some(runs) = v["runs"].as_array() {
        runs.as_slice()
    } else {
        std::slice::from_ref(v)
    };
    for run in runs {
        let style = Rc::new(
            serde_json::from_value::<Format>(merged(&base, run)).map_err(|e| e.to_string())?,
        );
        let face = fonts.primary(&style)?;
        let text = expand(run["text"].as_str().unwrap_or_default(), number, total)
            .replace("\r\n", "\n")
            .replace('\r', "\n");
        full.push_str(&text);
        styles.push((full.len(), style, face));
    }
    if full.len() > 2_000_000 {
        return Err("Text block exceeds 2 MB".into());
    }
    let bidi = unicode_bidi::BidiInfo::new(&full, None);
    let mut wrap = Wrapper {
        width,
        style: v,
        lines: vec![],
        current: Line::default(),
        spaces: vec![],
        space_width: 0.,
        first: true,
        base_size: num(v, "size", 12.),
    };
    let mut word = Vec::<Piece>::new();
    for (i, cluster) in full.grapheme_indices(true) {
        let space = cluster.chars().all(char::is_whitespace)
            && !matches!(cluster, "\u{a0}" | "\u{202f}" | "\u{2007}");
        if space && !word.is_empty() {
            for p in &mut word {
                p.shape()?
            }
            wrap.word(std::mem::take(&mut word))?;
        }
        if cluster == "\n" {
            wrap.flush(true);
            continue;
        }
        let (_, style, primary) = &styles[styles.partition_point(|(end, _, _)| *end <= i)];
        let text = if space { " " } else { cluster };
        let face = fonts.choose(primary, text, style)?;
        let level = bidi.levels[i];
        let script = text.chars().next().unwrap().script();
        if !space {
            if let Some(prev) = word.last_mut().filter(|p| {
                Rc::ptr_eq(&p.face, &face)
                    && Rc::ptr_eq(&p.style, style)
                    && p.level == level
                    && (p.script == script
                        || matches!(script, Script::Common | Script::Inherited)
                        || p.script == Script::Common)
            }) {
                prev.text.push_str(text);
                if prev.script == Script::Common {
                    prev.script = script
                }
                continue;
            }
        }
        let mut piece = Piece {
            text: text.to_owned(),
            style: style.clone(),
            face,
            level,
            script,
            glyphs: vec![],
            width: 0.,
        };
        if space {
            piece.shape()?;
            if cluster == "\t" {
                let tab = num(v, "tabWidth", style.size() * 4.);
                let pos = wrap.current.width + wrap.indent() + wrap.space_width;
                piece.width = tab - pos.rem_euclid(tab);
            }
            wrap.space_width += piece.width;
            if wrap.space_width <= width + 0.001 {
                wrap.spaces.push(piece);
            }
        } else {
            word.push(piece)
        }
    }
    if !word.is_empty() {
        for p in &mut word {
            p.shape()?
        }
        wrap.word(word)?;
    }
    wrap.flush(true);
    Ok(wrap.lines)
}

pub(super) fn height(lines: &[Line]) -> f32 {
    lines.split_last().map_or(0., |(last, rest)| {
        rest.iter().map(|l| l.advance).sum::<f32>() + last.height()
    })
}

pub fn measure(v: &Value) -> Result<Value, String> {
    let mut fonts = Fonts::default();
    let lines = layout(&mut fonts, v, num(v, "width", 14400.), 1, 1)?;
    let mut top = 0.;
    let mut boxes = Vec::new();
    for l in &lines {
        boxes.push(json!({"x":l.offset,"y":top,"width":l.width,"height":l.height(),"baseline":top+l.ascent}));
        top += l.advance;
    }
    Ok(
        json!({"lines":boxes,"width":lines.iter().map(|l|l.offset+l.width).fold(0.,f32::max),"height":height(&lines),"warnings":fonts.warnings}),
    )
}
