//! Native slide previews. One immutable layout tree drives JSON, SVG and PNG;
//! installed fonts supply text metrics, while all image inputs stay in-package.
use super::{
    archive::resolve_target,
    engine::PptxDocument,
    models::{Element, EmuRect, TextBody, TextRun},
    xmlutil::{hex_to_rgba, xml_escape_attr as attr},
};
use base64::{engine::general_purpose::STANDARD, Engine};
use resvg::{tiny_skia, usvg};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, HashMap},
    sync::{
        atomic::{AtomicU32, Ordering},
        Arc, LazyLock, Mutex, OnceLock,
    },
};
use usvg::fontdb;
type Relations = HashMap<String, String>;
pub fn emu_to_px(value: f64, scale: f64) -> f64 {
    value / 9525. * scale
}
pub fn pt_to_px(value: f64, scale: f64) -> f64 {
    value * 96. / 72. * scale
}
fn val(x: &Value, default: f64) -> f64 {
    x.as_f64().unwrap_or(default)
}
fn num(x: &Value) -> f64 {
    val(x, 0.)
}
fn txt(x: &Value) -> &str {
    x.as_str().unwrap_or("")
}
fn array(x: &Value) -> &[Value] {
    x.as_array().map(Vec::as_slice).unwrap_or_default()
}
fn data_uri(doc: &PptxDocument, path: &str) -> Value {
    let Some(data) = doc.archive.read_bytes(path).filter(|d| !d.is_empty()) else {
        return Value::Null;
    };
    let mime = match path
        .rsplit('.')
        .next()
        .unwrap_or("")
        .to_lowercase()
        .as_str()
    {
        "jpg" | "jpeg" => "image/jpeg",
        "png" => "image/png",
        "gif" => "image/gif",
        "svg" => "image/svg+xml",
        "webp" => "image/webp",
        _ => "application/octet-stream",
    };
    json!(format!("data:{mime};base64,{}", STANDARD.encode(data)))
}
fn fill(src: &Value, scale: f64, doc: &PptxDocument, rels: &Relations) -> Result<Value, String> {
    Ok(match txt(&src["type"]) {
        "none" | "" => json!({"type":"none"}),
        "solid" => json!({"type":"solid","color":src["color"].as_str().unwrap_or("#000000")}),
        "gradient" => {
            json!({"type":"gradient","stops":array(&src["stops"]),"angle":num(&src["angle"]),"path":src["path"]})
        }
        "pattern" => {
            json!({"type":"pattern","fg":src["fg"].as_str().unwrap_or("#000000"),"bg":src["bg"].as_str().unwrap_or("#FFFFFF"),"preset":src["preset"].as_str().unwrap_or("pct5")})
        }
        "image" => {
            let path = src["media_ref"]
                .as_str()
                .or_else(|| rels.get(txt(&src["rel_id"])).map(String::as_str))
                .unwrap_or("");
            let mut out = json!({"type":"image","media_ref":src["media_ref"],"rel_id":src["rel_id"],"data_uri":data_uri(doc,path)});
            if src["tile"].is_object() {
                let mut tile = src["tile"].clone();
                for key in ["tx", "ty"] {
                    tile[key] = json!(emu_to_px(num(&tile[key]), scale))
                }
                for key in ["sx", "sy"] {
                    tile[key] = json!(val(&tile[key], 1.) * scale)
                }
                out["tile"] = tile;
            }
            out
        }
        kind => return Err(format!("unsupported fill type: {kind}")),
    })
}
static FONTS: LazyLock<Arc<fontdb::Database>> = LazyLock::new(|| {
    let mut fonts = fontdb::Database::new();
    fonts.load_system_fonts();
    let choices = [
        "Aptos",
        "Calibri",
        "Carlito",
        "Liberation Sans",
        "DejaVu Sans",
        "Arial",
    ];
    if let Some(name) = choices.iter().find(|name| {
        fonts
            .faces()
            .any(|f| f.families.iter().any(|(s, _)| s == **name))
    }) {
        fonts.set_sans_serif_family(*name)
    }
    Arc::new(fonts)
});
#[derive(Clone, PartialEq)]
enum Font {
    System(fontdb::ID),
    Woff2(Arc<Vec<u8>>),
}
impl Font {
    fn with_data<T>(&self, read: impl FnOnce(&[u8], u32) -> T) -> Option<T> {
        match self {
            Self::System(id) => FONTS.with_face_data(*id, read),
            Self::Woff2(data) => Some(read(data, 0)),
        }
    }
}

// Pillow can also read a WOFF2 face selected by fontconfig. Only decompress
// installed system fonts, never bytes or file paths supplied by a slide.
fn installed_woff2(path: &std::path::Path) -> Option<Font> {
    use std::{fs, path::PathBuf, sync::Weak};
    type WebCache = Mutex<HashMap<PathBuf, Weak<Vec<u8>>>>;
    static CACHE: LazyLock<WebCache> = LazyLock::new(|| Mutex::new(HashMap::new()));
    if path.extension()?.to_str()? != "woff2" {
        return None;
    }
    let path = path.canonicalize().ok()?;
    if !path.starts_with("/usr/share/fonts") && !path.starts_with("/usr/local/share/fonts") {
        return None;
    }
    if let Some(data) = CACHE.lock().ok()?.get(&path).and_then(Weak::upgrade) {
        return Some(Font::Woff2(data));
    }
    let metadata = fs::metadata(&path).ok()?;
    if !metadata.is_file() || metadata.len() > 16 * 1024 * 1024 {
        return None;
    }
    let bytes = fs::read(&path).ok()?;
    let sfnt_size = u32::from_be_bytes(bytes.get(16..20)?.try_into().ok()?);
    if !bytes.starts_with(b"wOF2") || sfnt_size > 32 * 1024 * 1024 {
        return None;
    }
    let ttf = woff2_patched::convert_woff2_to_ttf(&mut &bytes[..]).ok()?;
    ttf_parser::Face::parse(&ttf, 0).ok()?;
    let data = Arc::new(ttf);
    let mut cache = CACHE.lock().ok()?;
    cache.retain(|_, entry| entry.strong_count() > 0);
    cache.insert(path, Arc::downgrade(&data));
    Some(Font::Woff2(data))
}

// Resolve fontconfig family aliases and select the requested style.
fn system_face(family: &str, bold: bool, italic: bool) -> Option<Font> {
    use std::{
        process::{Command, Stdio},
        time::Duration,
    };
    use wait_timeout::ChildExt;
    let style = match (bold, italic) {
        (true, true) => "Bold Italic",
        (true, false) => "Bold",
        (false, true) => "Italic",
        _ => "Regular",
    };
    let mut child = Command::new("fc-match")
        .args(["-f", "%{file}", "--", &format!("{family}:style={style}")])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    if !matches!(child.wait_timeout(Duration::from_secs(5)), Ok(Some(_))) {
        let _ = child.kill();
        let _ = child.wait();
        return None;
    }
    let output = child.wait_with_output().ok()?;
    if !output.status.success() {
        return None;
    }
    let path = std::path::Path::new(std::str::from_utf8(&output.stdout).ok()?);
    FONTS
        .faces()
        .find_map(|font| match &font.source {
            fontdb::Source::File(file) if file == path && font.index == 0 => {
                Some(Font::System(font.id))
            }
            _ => None,
        })
        .or_else(|| installed_woff2(path))
}

// Glyph availability depends on the resolved face, not the size. Cache it
// across wrapping/autofit passes. ASCII needs no lookup or allocation.
#[derive(Default)]
struct GlyphCoverage(OnceLock<Box<[AtomicU32]>>);

impl GlyphCoverage {
    fn missing(&self, ch: char, probe: impl FnOnce(char) -> bool) -> bool {
        if ch.is_ascii() {
            return false;
        }
        const SLOTS: usize = 4096;
        let slots = self
            .0
            .get_or_init(|| (0..SLOTS).map(|_| AtomicU32::new(0)).collect());
        // Store the full codepoint and the result together. A collision or
        // concurrent replacement only costs a new probe, never a false hit.
        let slot = &slots[ch as usize % SLOTS];
        let cached = slot.load(Ordering::Relaxed);
        if cached >> 1 == ch as u32 {
            return cached & 1 != 0;
        }
        let missing = probe(ch);
        slot.store((ch as u32) << 1 | u32::from(missing), Ordering::Relaxed);
        missing
    }
}

struct CachedFont {
    face: Font,
    coverage: GlyphCoverage,
}

fn font(family: &str, bold: bool, italic: bool) -> Option<Arc<CachedFont>> {
    type FaceCache = Mutex<HashMap<(String, bool, bool), Option<Arc<CachedFont>>>>;
    static CACHE: LazyLock<FaceCache> = LazyLock::new(|| Mutex::new(HashMap::new()));
    let family = family
        .split(',')
        .next()
        .unwrap_or("")
        .trim()
        .trim_matches(['\'', '"']);
    let key = (family.to_owned(), bold, italic);
    if let Some(id) = CACHE.lock().ok()?.get(&key).cloned() {
        return id;
    }
    let id = system_face(family, bold, italic).or_else(|| {
        FONTS
            .query(&fontdb::Query {
                families: &[
                    fontdb::Family::Name(family),
                    fontdb::Family::Name("DejaVu Sans"),
                    fontdb::Family::SansSerif,
                ],
                weight: if bold {
                    fontdb::Weight::BOLD
                } else {
                    fontdb::Weight::NORMAL
                },
                style: if italic {
                    fontdb::Style::Italic
                } else {
                    fontdb::Style::Normal
                },
                ..Default::default()
            })
            .map(Font::System)
    });
    let id = id.map(|face| {
        Arc::new(CachedFont {
            face,
            coverage: GlyphCoverage::default(),
        })
    });
    if let Ok(mut cache) = CACHE.lock() {
        if cache.len() >= 256 {
            cache.clear();
        }
        cache.insert(key, id.clone());
    }
    id
}

// Pillow measures a shaped run at integer pixel size in 26.6 (1/64 px)
// units. Keep the glyph cluster's advance on its first source character so a
// ligature or a combining mark does not get counted as multiple glyphs.
fn shape(face: &rustybuzz::Face<'_>, text: &str, size: f64, out: &mut Vec<(char, f64)>) {
    if text.is_empty() {
        return;
    }
    let start = out.len();
    let mut offsets = Vec::new();
    for (offset, ch) in text.char_indices() {
        offsets.push(offset);
        out.push((ch, 0.));
    }
    let mut input = rustybuzz::UnicodeBuffer::new();
    input.push_str(text);
    let glyphs = rustybuzz::shape(face, &[], input);
    let scale = size * 64. / face.units_per_em() as f64;
    for (info, pos) in glyphs.glyph_infos().iter().zip(glyphs.glyph_positions()) {
        if let Ok(index) = offsets.binary_search(&(info.cluster as usize)) {
            let glyph = ttf_parser::GlyphId(info.glyph_id as u16);
            let nominal = face.glyph_hor_advance(glyph).unwrap_or_default() as f64;
            let adjust = pos.x_advance as f64 - nominal;
            // HarfBuzz rounds positioning adjustments towards +∞ on half
            // steps, including the negative kerning on pairs such as "AV".
            out[start + index].1 +=
                ((nominal * scale).round() + (adjust * scale + 0.5).floor()) / 64.;
        }
    }
}

fn measure(style: &Value, text: &str) -> (f64, Vec<(char, f64)>) {
    let size = num(&style["font_size"]).round_ties_even().max(1.);
    let primary = font(
        txt(&style["font_family"]),
        style["bold"] == true,
        style["italic"] == true,
    );
    if let Some(id) = primary {
        if let Some(Some(value)) = id.face.with_data(|bytes, index| {
            let face = rustybuzz::Face::from_slice(bytes, index)?;
            let ascent = (face.ascender() as f64 * size / face.units_per_em() as f64).ceil();
            let mut pairs = Vec::with_capacity(text.len());
            if text.is_ascii() {
                shape(&face, text, size, &mut pairs);
                return Some((ascent, pairs));
            }
            let mut start = 0;
            let mut fallback = false;
            let mut append = |segment: &str, substitute: bool| {
                if substitute {
                    if let Some(other) =
                        font("DejaVu Sans", false, false).filter(|x| x.face != id.face)
                    {
                        if let Some(Some(())) = other.face.with_data(|data, idx| {
                            let substitute = rustybuzz::Face::from_slice(data, idx)?;
                            shape(&substitute, segment, size, &mut pairs);
                            Some(())
                        }) {
                            return;
                        }
                    }
                }
                shape(&face, segment, size, &mut pairs);
            };
            for (at, ch) in text.char_indices() {
                let missing = id.coverage.missing(ch, |c| face.glyph_index(c).is_none());
                if missing != fallback {
                    append(&text[start..at], fallback);
                    start = at;
                    fallback = missing;
                }
            }
            append(&text[start..], fallback);
            Some((ascent, pairs))
        }) {
            return value;
        }
    }
    (
        size,
        text.chars()
            .map(|c| {
                let ratio = if c.is_whitespace() {
                    0.33
                } else if c as u32 >= 0x3000 {
                    1.
                } else {
                    0.6
                };
                (c, size * ratio)
            })
            .collect(),
    )
}
fn marker(number: i64, kind: &str) -> String {
    let mut n = number;
    let mut text = String::new();
    if kind.starts_with("alpha") {
        while n > 0 {
            n -= 1;
            text.insert(0, (b'A' + (n % 26) as u8) as char);
            n /= 26
        }
    } else if kind.starts_with("roman") && n <= 32_767 {
        for (value, roman) in [
            (1000, "M"),
            (900, "CM"),
            (500, "D"),
            (400, "CD"),
            (100, "C"),
            (90, "XC"),
            (50, "L"),
            (40, "XL"),
            (10, "X"),
            (9, "IX"),
            (5, "V"),
            (4, "IV"),
            (1, "I"),
        ] {
            while n >= value {
                n -= value;
                text += roman
            }
        }
    } else {
        text = number.to_string()
    }
    if (kind.starts_with("alpha") && !kind.starts_with("alphaUc"))
        || (kind.starts_with("roman") && !kind.starts_with("romanUc"))
    {
        text = text.to_lowercase()
    }
    if kind.ends_with("ParenBoth") {
        format!("({text})")
    } else if kind.ends_with("ParenR") {
        format!("{text})")
    } else if kind.ends_with("Plain") {
        text
    } else {
        format!("{text}.")
    }
}
fn run_style(r: &TextRun, scale: f64, font_scale: f64) -> Value {
    json!({
        "text":"",
        "font_size":pt_to_px(r.font_size.unwrap_or(18.),scale) * font_scale,
        "font_family":r.font_family.as_deref().filter(|s| !s.is_empty()).unwrap_or("Aptos, Calibri, sans-serif"),
        "color":r.color.as_deref().filter(|s| !s.is_empty()).unwrap_or("#000000"),
        "bold":r.bold.unwrap_or(false),
        "italic":r.italic.unwrap_or(false),
        "underline":r.underline.unwrap_or(false),
        "letter_spacing":pt_to_px(r.letter_spacing.unwrap_or(0.),scale) * font_scale,
    })
}
fn layout_scale(body: &TextBody, w: f64, h: f64, scale: f64, font_scale: f64) -> Value {
    let inset = |key: &str| {
        let emu = match body.insets.as_ref().filter(|m| !m.is_empty()) {
            Some(values) => values.get(key).copied().unwrap_or(0),
            None if matches!(key, "l" | "r") => 91_440,
            None => 45_720,
        };
        emu_to_px(emu as f64, scale)
    };
    let (l, t, r, b) = (inset("l"), inset("t"), inset("r"), inset("b"));
    let mut cursor = t;
    let mut lines = vec![];
    let mut width = 0f64;
    let mut counters = BTreeMap::new();
    let wrap = body.wrap != Some(false);
    for (i, p) in body.paragraphs.iter().enumerate() {
        cursor += pt_to_px(p.space_before.unwrap_or_default(), scale);
        let margin = emu_to_px(p.mar_l.unwrap_or_default() as f64, scale);
        let indent = emu_to_px(p.indent.unwrap_or_default() as f64, scale);
        let mut runs: Vec<(Value, String)> = Vec::new();
        for run in &p.runs {
            let style = run_style(run, scale, font_scale);
            if let Some((_, text)) = runs.last_mut().filter(|(s, _)| *s == style) {
                text.push_str(&run.text);
            } else {
                runs.push((style, run.text.clone()));
            }
        }
        if let Some(bullet) = p
            .bullet
            .as_ref()
            .filter(|m| !m.is_empty() && m.get("type") != Some(&json!("none")))
        {
            let bullet = Value::Object(bullet.clone());
            let prefix = if bullet["type"] == "number" {
                let level = p.level.unwrap_or(0);
                counters.retain(|k, _| *k <= level);
                let count = counters
                    .entry(level)
                    .or_insert(bullet["start_at"].as_i64().unwrap_or(1).saturating_sub(1));
                *count = (*count).saturating_add(1);
                marker(
                    *count,
                    bullet["num_type"].as_str().unwrap_or("arabicPeriod"),
                )
            } else {
                bullet["char"].as_str().unwrap_or("•").to_owned()
            };
            if let Some((_, text)) = runs.first_mut() {
                text.insert_str(0, &format!("{prefix} "));
            } else {
                runs.push((
                    run_style(&TextRun::default(), scale, font_scale),
                    format!("{prefix} "),
                ));
            }
        }
        let mut wrapped = vec![Vec::<(usize, char, f64, f64)>::new()];
        let mut used = 0.;
        for (j, (style, text)) in runs.iter().enumerate() {
            let (ascent, metrics) = measure(style, text);
            let spacing = num(&style["letter_spacing"]);
            for (ch, advance) in metrics {
                if ch == '\n' || ch == '\u{b}' {
                    wrapped.push(vec![]);
                    used = 0.;
                    continue;
                }
                let capacity =
                    (w - r - l - margin - if wrapped.len() == 1 { indent } else { 0. }).max(1.);
                let line = wrapped.last_mut().unwrap();
                let mut dx = advance
                    + if line.last().is_some_and(|p| p.0 == j) {
                        spacing
                    } else {
                        0.
                    };
                if wrap && !line.is_empty() && used + dx > capacity {
                    let mut spill = vec![];
                    if !ch.is_whitespace() {
                        if let Some(split) = line.iter().rposition(|p| p.1 == ' ') {
                            spill = line.split_off(split + 1);
                            let previous = line.pop().unwrap();
                            if let Some(first) = spill.first_mut().filter(|p| p.0 == previous.0) {
                                first.2 -= num(&runs[first.0].0["letter_spacing"]);
                            }
                        }
                    }
                    used = spill.iter().map(|c| c.2).sum::<f64>();
                    dx = advance
                        + if spill.last().is_some_and(|p| p.0 == j) {
                            spacing
                        } else {
                            0.
                        };
                    wrapped.push(spill);
                    if ch.is_whitespace() && wrapped.last().unwrap().is_empty() {
                        continue;
                    }
                }
                wrapped.last_mut().unwrap().push((j, ch, dx, ascent));
                used += dx;
            }
        }
        for (j, line) in wrapped.into_iter().enumerate() {
            let x = l + margin + if j == 0 { indent } else { 0. };
            let mut size = 0f64;
            let mut ascent = 0f64;
            let mut pieces = Vec::new();
            let mut line_width = 0.;
            let mut first = 0;
            while first < line.len() {
                let style = &runs[line[first].0].0;
                size = size.max(num(&style["font_size"]));
                let mut text = String::new();
                while first < line.len() && runs[line[first].0].0 == *style {
                    let (_, c, _, a) = line[first];
                    ascent = ascent.max(a);
                    text.push(c);
                    first += 1
                }
                // A wrap can break a kern pair or ligature. Shape the final
                // piece independently, with spacing only *between* letters.
                let (_, measured) = measure(style, &text);
                line_width += measured.iter().map(|p| p.1).sum::<f64>()
                    + measured.len().saturating_sub(1) as f64 * num(&style["letter_spacing"]);
                let mut piece = style.clone();
                piece["text"] = json!(text);
                pieces.push(piece);
            }
            if size <= 0. {
                size = pt_to_px(18., scale) * font_scale
            }
            if ascent <= 0. {
                ascent = size
            }
            let height = p
                .line_exact
                .map(|v| pt_to_px(v, scale) * font_scale)
                .unwrap_or(size * p.line_height.filter(|x| *x != 0.).unwrap_or(120.) / 100.);
            lines.push(json!({"x":x,"y":cursor+ascent,"height":height,"width":line_width,"runs":pieces,"align":p.align.as_deref().unwrap_or("left"),"paragraph_index":i}));
            width = width.max(x + line_width + r);
            cursor += height;
        }
        if i + 1 < body.paragraphs.len() {
            cursor += pt_to_px(p.space_after.unwrap_or(0.), scale)
        }
    }
    let content = cursor - t;
    let spare = (h - t - b - content).max(0.);
    let dy = match body.anchor.as_deref() {
        Some("middle") => spare / 2.,
        Some("bottom") => spare,
        _ => 0.,
    };
    for line in &mut lines {
        line["y"] = json!(num(&line["y"]) + dy)
    }
    json!({"insets":{"l":l,"t":t,"r":r,"b":b},"lines":lines,"height":content,"width":width,"wrap":wrap})
}
fn layout(body: Option<&TextBody>, w: f64, h: f64, scale: f64) -> Value {
    let Some(body) = body else { return Value::Null };
    let mut high = body.font_scale.unwrap_or(1.).max(0.01);
    let mut low = 0.01;
    let fits = |v: &Value| {
        num(&v["height"]) + num(&v["insets"]["t"]) + num(&v["insets"]["b"]) <= h
            && num(&v["width"]) <= w
    };
    let mut result = layout_scale(body, w, h, scale, high);
    if body.autofit.as_deref() == Some("shrink") && !fits(&result) {
        for _ in 0..12 {
            let mid = (high + low) / 2.;
            let trial = layout_scale(body, w, h, scale, mid);
            if fits(&trial) {
                low = mid;
                result = trial
            } else {
                high = mid
            }
        }
    }
    result
}
fn bounds(r: &EmuRect, scale: f64) -> Value {
    json!({"x":emu_to_px(r.x as f64,scale),"y":emu_to_px(r.y as f64,scale),"width":emu_to_px(r.cx as f64,scale),"height":emu_to_px(r.cy as f64,scale)})
}
fn node(e: &Element, scale: f64, doc: &PptxDocument, rels: &Relations) -> Result<Value, String> {
    let rect = bounds(&e.transform.offset, scale);
    let stroke = if let Some(s) = e.stroke.as_ref().filter(|m| !m.is_empty()) {
        let s = Value::Object(s.clone());
        if s["fill"]["type"] == "none" {
            Value::Null
        } else {
            json!({"color":s["fill"]["color"].as_str().unwrap_or("#000000"),"fill":fill(&s["fill"],1.,doc,rels)?,"width":emu_to_px(val(&s["width"],12700.),scale).max(0.5),"dash":s["dash"],"cap":s["cap"],"head_end":s["head_end"],"tail_end":s["tail_end"]})
        }
    } else {
        Value::Null
    };
    let mut out = json!({"id":e.id,"type":e.r#type,"name":e.name,"box":rect,"rotation":e.transform.rot as f64/60_000.,"flip_h":e.transform.flip_h,"flip_v":e.transform.flip_v,"fill":fill(&json!(e.fill),scale,doc,rels)?,"stroke":stroke,"opacity":e.opacity.unwrap_or(1.),"scale":scale});
    match e.r#type.as_str() {
        "shape" | "text" | "connector" => {
            out["geometry"] = json!(e.preset_geometry.as_deref().unwrap_or("rect"));
            out["adjust"] = json!(e.adjust);
            out["text"] = layout(
                e.text.as_ref(),
                num(&rect["width"]),
                num(&rect["height"]),
                scale,
            )
        }
        "picture" => {
            out["media_ref"] = json!(e.media_ref);
            out["data_uri"] = data_uri(doc, e.media_ref.as_deref().unwrap_or(""));
            out["src_rect"] = json!(e.src_rect)
        }
        "group" => {
            out["children"] = Value::Array(
                e.children
                    .iter()
                    .map(|e| node(e, scale, doc, rels))
                    .collect::<Result<_, _>>()?,
            );
            if let Some(child) = e.child_offset.as_ref().filter(|r| r.cx != 0 && r.cy != 0) {
                out["child_box"] = bounds(child, scale)
            }
        }
        "table" => {
            let cols = e
                .col_widths
                .iter()
                .map(|v| emu_to_px(*v as f64, scale))
                .collect::<Vec<_>>();
            let rows = e
                .row_heights
                .iter()
                .map(|v| emu_to_px(*v as f64, scale))
                .collect::<Vec<_>>();
            let mut cells = vec![];
            for (i, row) in e.rows.iter().enumerate() {
                let mut rendered = vec![];
                for (j, cell) in row.iter().enumerate() {
                    let c = Value::Object(cell.clone());
                    let cs = c["grid_span"].as_u64().unwrap_or(1) as usize;
                    let rs = c["row_span"].as_u64().unwrap_or(1) as usize;
                    let w = cols.iter().skip(j).take(cs).sum();
                    let h = rows.iter().skip(i).take(rs).sum();
                    let text = serde_json::from_value::<TextBody>(c["text"].clone()).ok();
                    rendered.push(json!({"text":layout(text.as_ref(),w,h,scale),"fill":fill(&c["fill"],1.,doc,rels)?,"merged":c["merged"]==true,"grid_span":cs,"row_span":rs}));
                }
                cells.push(rendered);
            }
            out["columns"] = json!(cols);
            out["rows"] = json!(rows);
            out["cells"] = json!(cells);
        }
        "chart" => out["chart"] = json!(e.chart.clone().unwrap_or_default()),
        _ => out["kind"] = json!(e.kind.as_deref().unwrap_or("unknown")),
    }
    Ok(out)
}
pub fn build_render_slide(
    doc: &PptxDocument,
    slide_index: usize,
    fit_width_px: i64,
) -> Result<Value, String> {
    let slide = doc.slide(slide_index)?;
    let size = &doc.deck.size;
    if size.cx <= 0 || size.cy <= 0 {
        return Err("slide dimensions must be positive".into());
    }
    if fit_width_px <= 0 {
        return Err("preview width must be positive".into());
    }
    let scale = fit_width_px as f64 / emu_to_px(size.cx as f64, 1.);
    let viewport =
        json!({"scale":scale,"width":fit_width_px,"height":emu_to_px(size.cy as f64,scale)});
    let mut nodes = vec![];
    let mut background = Value::Null;
    for (path, elements) in slide
        .inherited_drawings
        .iter()
        .map(|(s, e)| (s, e))
        .chain(std::iter::once((&slide.path, &slide.elements)))
    {
        let relations = doc
            .archive
            .read_rels(path)?
            .into_iter()
            .filter(|(_, r)| !r.external())
            .map(|(k, r)| (k, resolve_target(path, &r.target)))
            .collect::<Relations>();
        if path == &slide.path {
            background = if slide.background.as_ref().is_none_or(|v| v.is_empty()) {
                json!({"type":"solid","color":"#FFFFFF"})
            } else {
                fill(&json!(slide.background), scale, doc, &relations)?
            };
        }
        for e in elements {
            nodes.push(node(e, scale, doc, &relations)?)
        }
    }
    Ok(json!({"slide_index":slide_index,"size":viewport,"background":background,"nodes":nodes}))
}
fn rgba(s: &str) -> (String, f64) {
    if s.len() == 9 && s.starts_with('#') && s.is_ascii() {
        if let Ok(a) = u8::from_str_radix(&s[7..], 16) {
            return (s[..7].to_owned(), a as f64 / 255.);
        }
    }
    (s.to_owned(), 1.)
}
fn dims(b: &Value) -> [f64; 4] {
    ["x", "y", "width", "height"].map(|k| num(&b[k]))
}
fn stroke_dashes(stroke: &Value) -> Vec<f64> {
    let units: &[i32] = match txt(&stroke["dash"]) {
        "dash" => &[4, 3],
        "dot" => &[1, 3],
        "dashDot" => &[4, 3, 1, 3],
        "lgDash" => &[8, 3],
        "lgDashDot" => &[8, 3, 1, 3],
        "lgDashDotDot" => &[8, 3, 1, 3, 1, 3],
        "sysDash" => &[3, 1],
        "sysDot" => &[1, 1],
        "sysDashDot" => &[3, 1, 1, 1],
        "sysDashDotDot" => &[3, 1, 1, 1, 1, 1],
        _ => &[],
    };
    units
        .iter()
        .map(|n| *n as f64 * num(&stroke["width"]).max(0.1))
        .collect()
}
fn dashed_line(x: f64, y: f64, w: f64, h: f64, pattern: &[f64]) -> Option<String> {
    use std::fmt::Write;
    let length = w.hypot(h);
    // Keep native dasharray rendering for pathological off-canvas geometry.
    if pattern.is_empty()
        || length / pattern.iter().sum::<f64>() * pattern.len() as f64 > 1_000_000.
    {
        return None;
    }
    let mut path = String::new();
    let mut start = 0.;
    for (index, step) in pattern.iter().cycle().enumerate() {
        if start >= length {
            break;
        }
        let end = (start + step).min(length);
        if index % 2 == 0 {
            if !path.is_empty() {
                path.push(' ');
            }
            write!(
                path,
                "M {:.3} {:.3} L {:.3} {:.3}",
                x + w * start / length,
                y + h * start / length,
                x + w * end / length,
                y + h * end / length
            )
            .ok()?;
        }
        start = end;
    }
    Some(path)
}
fn style(paint: Option<&str>, stroke: &Value, line: &str, opacity: f64) -> String {
    let mut style = if let Some(paint) = paint {
        let (color, a) = rgba(paint);
        format!(r#"fill="{}" fill-opacity="{a:.3}""#, attr(&color))
    } else {
        r#"fill="none""#.to_string()
    };
    if stroke.is_object() {
        let (color, a) = rgba(line);
        let cap = match txt(&stroke["cap"]) {
            "rnd" => "round",
            "sq" => "square",
            _ => "butt",
        };
        style += &format!(
            r#" stroke="{}" stroke-opacity="{a:.3}" stroke-width="{:.2}" stroke-linecap="{cap}""#,
            attr(&color),
            num(&stroke["width"])
        );
        let dashes = stroke_dashes(stroke);
        if !dashes.is_empty() {
            let dashes = dashes
                .iter()
                .map(|n| format!("{n:?}"))
                .collect::<Vec<_>>()
                .join(" ");
            style += &format!(r#" stroke-dasharray="{dashes}""#)
        }
    } else {
        style += r#" stroke="none""#
    }
    if opacity < 0.999 {
        style += &format!(r#" opacity="{:.3}""#, opacity.clamp(0., 1.))
    }
    style
}
fn transform(node: &Value, flip_h: bool, flip_v: bool) -> String {
    let [x, y, w, h] = dims(&node["box"]);
    let mut tr = vec![];
    let rot = num(&node["rotation"]);
    if rot != 0. {
        tr.push(format!(
            "rotate({rot:.3} {:.3} {:.3})",
            x + w / 2.,
            y + h / 2.
        ))
    }
    if flip_h {
        tr.push(format!("translate({:.3} 0) scale(-1 1)", x * 2. + w))
    }
    if flip_v {
        tr.push(format!("translate(0 {:.3}) scale(1 -1)", y * 2. + h))
    }
    if tr.is_empty() {
        String::new()
    } else {
        format!(r#" transform="{}""#, tr.join(" "))
    }
}
fn text_svg(layout: &Value, x: f64, y: f64, w: f64) -> String {
    let mut result = String::new();
    for line in array(&layout["lines"]) {
        let left = num(&line["x"]);
        let right = num(&layout["insets"]["r"]);
        let (anchor, dx) = match txt(&line["align"]) {
            "center" => ("middle", x + (left + w - right) / 2.),
            "right" => ("end", x + w - right),
            _ => ("start", x + left),
        };
        let dy = y + num(&line["y"]);
        result += &format!(
            r#"<text xml:space="preserve" x="{dx:.3}" y="{dy:.3}" text-anchor="{anchor}">"#
        );
        for run in array(&line["runs"]) {
            let (color, alpha) = rgba(txt(&run["color"]));
            let mut attrs = format!(
                r#"font-family="{}" font-size="{:.2}" fill="{}" fill-opacity="{alpha:.3}""#,
                attr(txt(&run["font_family"])),
                num(&run["font_size"]),
                attr(&color)
            );
            if run["bold"] == true {
                attrs += r#" font-weight="700""#
            }
            if run["italic"] == true {
                attrs += r#" font-style="italic""#
            }
            if num(&run["letter_spacing"]) != 0. {
                attrs += &format!(r#" letter-spacing="{:.2}""#, num(&run["letter_spacing"]))
            }
            if run["underline"] == true {
                attrs += r#" text-decoration="underline""#
            }
            result += &format!("<tspan {attrs}>{}</tspan>", attr(txt(&run["text"])));
        }
        result += "</text>"
    }
    result
}
fn pattern_tile(fill: &Value) -> image::RgbaImage {
    let pixel = |color: &str| {
        let (r, g, b, a) = hex_to_rgba(Some(color), 1.);
        image::Rgba([r, g, b, a])
    };
    let fg = pixel(fill["fg"].as_str().unwrap_or("#000000"));
    let bg = pixel(fill["bg"].as_str().unwrap_or("#FFFFFF"));
    let preset = fill["preset"].as_str().unwrap_or("pct5");
    image::RgbaImage::from_fn(8, 8, |x, y| {
        let draw = match preset {
            p if p.starts_with("pct") => {
                let density = match p {
                    "pct10" => 6,
                    "pct20" => 13,
                    "pct25" => 16,
                    "pct30" => 19,
                    "pct40" => 26,
                    "pct50" => 32,
                    "pct60" => 38,
                    "pct70" => 45,
                    "pct75" => 48,
                    "pct80" => 51,
                    "pct90" => 58,
                    _ => 3,
                };
                let mut rank = 0;
                for bit in 0..3 {
                    let xb = (x >> bit) & 1;
                    let yb = (y >> bit) & 1;
                    rank |= ((xb ^ yb) << (2 * bit + 1)) | (yb << (2 * bit));
                }
                rank < density
            }
            "horz" | "ltHorz" | "dkHorz" | "narHorz" | "dashHorz" => y == 0,
            "cross" | "smGrid" | "lgGrid" => x == 0 || y == 0,
            "vert" | "ltVert" | "dkVert" | "narVert" | "dashVert" => x == 0,
            "dnDiag" | "ltDnDiag" | "dkDnDiag" | "wdDnDiag" | "dashDnDiag" => x == y,
            "diagCross" | "trellis" => x == y || x + y == 7,
            _ => x + y == 7,
        };
        if draw {
            fg
        } else {
            bg
        }
    })
}
fn paint(fill: &Value, rect: [f64; 4], defs: &mut Vec<String>, name: &str) -> String {
    let [mut x, mut y, mut w, mut h] = rect;
    let id = format!("{name}-{}", defs.len() + 1);
    match txt(&fill["type"]) {
        "solid" => return fill["color"].as_str().unwrap_or("#000000").to_owned(),
        "gradient" if !array(&fill["stops"]).is_empty() => {
            let mut list = array(&fill["stops"]).iter().collect::<Vec<_>>();
            list.sort_by(|a, b| num(&a["pos"]).total_cmp(&num(&b["pos"])));
            let mut stops = String::new();
            for s in list {
                let (c, a) = rgba(s["color"].as_str().unwrap_or("#000000"));
                stops += &format!(
                    r#"<stop offset="{:.3}%" stop-color="{}" stop-opacity="{a:.3}"/>"#,
                    num(&s["pos"]).clamp(0., 1.) * 100.,
                    attr(&c)
                )
            }
            if !txt(&fill["path"]).is_empty() {
                defs.push(format!(r#"<radialGradient id="{id}" cx="50%" cy="50%" r="50%">{stops}</radialGradient>"#))
            } else {
                let (dy, dx) = num(&fill["angle"]).to_radians().sin_cos();
                let d = (dx.abs() * w + dy.abs() * h) / 2.;
                let (cx, cy) = (x + w / 2., y + h / 2.);
                defs.push(format!(r#"<linearGradient id="{id}" gradientUnits="userSpaceOnUse" x1="{:?}" y1="{:?}" x2="{:?}" y2="{:?}">{stops}</linearGradient>"#,cx-dx*d,cy-dy*d,cx+dx*d,cy+dy*d))
            }
        }
        "pattern" => {
            let mut png = std::io::Cursor::new(Vec::new());
            if pattern_tile(fill)
                .write_to(&mut png, image::ImageFormat::Png)
                .is_err()
            {
                return "none".into();
            }
            let uri = STANDARD.encode(png.into_inner());
            defs.push(format!(r#"<pattern id="{id}" patternUnits="userSpaceOnUse" x="{x:?}" y="{y:?}" width="8" height="8"><image href="data:image/png;base64,{uri}" width="8" height="8"/></pattern>"#));
        }
        "image" if !txt(&fill["data_uri"]).is_empty() && w > 0. && h > 0. => {
            let uri = txt(&fill["data_uri"]);
            let (mut columns, mut rows) = (1, 1);
            let tile = &fill["tile"];
            if tile.is_object() {
                if let Some(size) = uri
                    .split_once(',')
                    .and_then(|(_, s)| STANDARD.decode(s).ok())
                    .and_then(|b| imagesize::blob_size(&b).ok())
                {
                    let (tw, th) = (
                        (size.width as f64 * val(&tile["sx"], 1.))
                            .round_ties_even()
                            .max(1.),
                        (size.height as f64 * val(&tile["sy"], 1.))
                            .round_ties_even()
                            .max(1.),
                    );
                    let align = txt(&tile["algn"]);
                    let ax = match align {
                        "t" | "ctr" | "b" => 0.5,
                        "tr" | "r" | "br" => 1.,
                        _ => 0.,
                    };
                    let ay = match align {
                        "l" | "ctr" | "r" => 0.5,
                        "bl" | "b" | "br" => 1.,
                        _ => 0.,
                    };
                    x += (w - tw) * ax + num(&tile["tx"]);
                    y += (h - th) * ay + num(&tile["ty"]);
                    w = tw;
                    h = th;
                }
                if matches!(txt(&tile["flip"]), "x" | "xy") {
                    columns = 2
                }
                if matches!(txt(&tile["flip"]), "y" | "xy") {
                    rows = 2
                }
            }
            // The mirrored transform is a pixel permutation at native size.
            // Bicubic sampling otherwise bleeds the opposite pixel into it.
            let sampling =
                if tile.is_object() && val(&tile["sx"], 1.) == 1.0 && val(&tile["sy"], 1.) == 1.0 {
                    r#" image-rendering="optimizeSpeed""#
                } else {
                    ""
                };
            defs.push(format!(r#"<image id="{id}-image" href="{}" width="{w}" height="{h}" preserveAspectRatio="none"{sampling}/>"#,attr(uri)));
            let mut images = String::new();
            for row in 0..rows {
                for col in 0..columns {
                    images += &format!(
                        r##"<use href="#{id}-image" xlink:href="#{id}-image" transform="translate({} {}) scale({} {})"/>"##,
                        2. * col as f64 * w,
                        2. * row as f64 * h,
                        1 - 2 * col,
                        1 - 2 * row
                    )
                }
            }
            defs.push(format!(r#"<pattern id="{id}" patternUnits="userSpaceOnUse" x="{x}" y="{y}" width="{}" height="{}">{images}</pattern>"#,columns as f64*w,rows as f64*h));
        }
        _ => return "none".into(),
    }
    format!("url(#{id})")
}
fn corner_rect_path(rect: [f64; 4], geometry: &str, adjust: &Value) -> String {
    let [x, y, w, h] = rect;
    let (right, bottom, short) = (x + w, y + h, w.min(h).max(0.));
    let (d1, d2) = match geometry {
        "snip2DiagRect" => (0., 16667.),
        "snipRoundRect" => (16667., 16667.),
        _ => (16667., 0.),
    };
    let first_key = if matches!(geometry, "roundRect" | "round1Rect" | "snip1Rect") {
        "adj"
    } else {
        "adj1"
    };
    let first = short * val(&adjust[first_key], d1).clamp(0., 50000.) / 100000.;
    let second = short * val(&adjust["adj2"], d2).clamp(0., 50000.) / 100000.;
    let [tl, tr, br, bl] = match geometry {
        "roundRect" => [first; 4],
        "round1Rect" | "snip1Rect" => [0., first, 0., 0.],
        "round2SameRect" | "snip2SameRect" => [first, first, second, second],
        "round2DiagRect" | "snip2DiagRect" => [first, second, first, second],
        _ => [first, second, 0., 0.],
    };
    let rounded = geometry.starts_with("round");
    let mut path = format!("M {:.3} {y:.3}", x + tl);
    for (x0, y0, x1, y1, s, round) in [
        (right - tr, y, right, y + tr, tr, rounded),
        (right, bottom - br, right - br, bottom, br, rounded),
        (x + bl, bottom, x, bottom - bl, bl, rounded),
        (
            x,
            y + tl,
            x + tl,
            y,
            tl,
            rounded || geometry == "snipRoundRect",
        ),
    ] {
        path += &format!(" L {x0:.3} {y0:.3}");
        if s > 0. {
            if round {
                path += &format!(" A {s:.3} {s:.3} 0 0 1 {x1:.3} {y1:.3}")
            } else {
                path += &format!(" L {x1:.3} {y1:.3}")
            }
        }
    }
    path + " Z"
}
fn shape_svg(n: &Value, defs: &mut Vec<String>, fh: bool, fv: bool) -> String {
    let rect = dims(&n["box"]);
    let [x, y, w, h] = rect;
    let (w, h) = (w.max(0.), h.max(0.));
    let (right, bottom, mid_x, mid_y) = (x + w, y + h, x + w / 2., y + h / 2.);
    let fill = paint(
        &n["fill"],
        rect,
        defs,
        if n["fill"]["type"] == "image" {
            "img"
        } else {
            "paint"
        },
    );
    let stroke = &n["stroke"];
    let color = paint(&stroke["fill"], rect, defs, "stroke");
    let opacity = val(&n["opacity"], 1.);
    let style = style(Some(&fill), stroke, &color, opacity);
    let geometry = if n["type"] == "connector" {
        "line"
    } else {
        txt(&n["geometry"])
    };
    let a = &n["adjust"];
    let shape = match geometry {
        "ellipse" => format!(
            r#"<ellipse cx="{mid_x:.3}" cy="{mid_y:.3}" rx="{:.3}" ry="{:.3}" {style}/>"#,
            w / 2.,
            h / 2.
        ),
        "arc" | "pie" | "chord" => {
            let start = (num(&a["adj1"]) / 60000.).to_radians();
            let end = (val(&a["adj2"], 16200000.) / 60000.).to_radians();
            let large =
                i32::from((end - start).rem_euclid(std::f64::consts::TAU) > std::f64::consts::PI);
            let mut path = format!(
                "M {:.3} {:.3} A {:.3} {:.3} 0 {large} 1 {:.3} {:.3}",
                x + w / 2. * (1. + start.cos()),
                y + h / 2. * (1. + start.sin()),
                w / 2.,
                h / 2.,
                x + w / 2. * (1. + end.cos()),
                y + h / 2. * (1. + end.sin())
            );
            if geometry == "pie" {
                path += &format!(" L {mid_x:.3} {mid_y:.3} Z")
            } else if geometry == "chord" {
                path += " Z"
            }
            format!(r#"<path d="{path}" {style}/>"#)
        }
        "roundRect" | "round1Rect" | "round2SameRect" | "round2DiagRect" | "snip1Rect"
        | "snip2SameRect" | "snip2DiagRect" | "snipRoundRect" => format!(
            r#"<path d="{}" {style}/>"#,
            corner_rect_path(rect, geometry, a)
        ),
        "chevron" | "rightArrow" => {
            let key = if geometry == "chevron" { "adj" } else { "adj2" };
            let head = w.min(w.min(h) * (val(&a[key], 50000.) / 100000.).max(0.));
            let mut points = vec![(right - head, y), (right, mid_y), (right - head, bottom)];
            if geometry == "chevron" {
                points.insert(0, (x, y));
                points.extend([(x, bottom), (x + head, mid_y)])
            } else {
                let shaft = h * (val(&a["adj1"], 50000.) / 100000.).clamp(0., 1.);
                let top = y + (h - shaft) / 2.;
                points.splice(0..0, [(x, top), (right - head, top)]);
                points.extend([(right - head, top + shaft), (x, top + shaft)]);
            }
            let vertices = points
                .iter()
                .map(|(x, y)| format!("{x:.3},{y:.3}"))
                .collect::<Vec<_>>()
                .join(" ");
            format!(r#"<polygon points="{vertices}" {style}/>"#)
        }
        "triangle" | "rtTriangle" => format!(
            r#"<path d="M {:.3} {y:.3} L {right:.3} {bottom:.3} L {x:.3} {bottom:.3} Z" {style}/>"#,
            if geometry == "rtTriangle" { x } else { mid_x }
        ),
        "parallelogram" => {
            let offset = w.min(w.min(h) * (val(&a["adj"], 25000.) / 100000.).max(0.));
            format!(
                r#"<path d="M {:.3} {y:.3} H {right:.3} L {:.3} {bottom:.3} H {x:.3} Z" {style}/>"#,
                x + offset,
                right - offset
            )
        }
        "line" | "straightConnector1" => {
            if let Some(path) = dashed_line(x, y, w, h, &stroke_dashes(stroke)) {
                let mut solid = stroke.clone();
                solid["dash"] = Value::Null;
                let style = self::style(None, &solid, &color, opacity);
                format!(r#"<path d="{path}" {style}/>"#)
            } else {
                format!(
                    r#"<line x1="{x:.3}" y1="{y:.3}" x2="{right:.3}" y2="{bottom:.3}" {style}/>"#
                )
            }
        }
        "diamond" => format!(
            r#"<path d="M {mid_x:.3} {y:.3} L {right:.3} {mid_y:.3} L {mid_x:.3} {bottom:.3} L {x:.3} {mid_y:.3} Z" {style}/>"#
        ),
        _ => format!(r#"<rect x="{x:.3}" y="{y:.3}" width="{w:.3}" height="{h:.3}" {style}/>"#),
    };
    let tr = transform(n, n["flip_h"] == true, n["flip_v"] == true);
    let tt = transform(n, fh, fv);
    let text = text_svg(&n["text"], x, y, w);
    format!(r#"<g{tr}>{shape}</g><g{tt} opacity="{opacity:.3}">{text}</g>"#)
}
fn picture_svg(n: &Value, defs: &mut Vec<String>) -> String {
    let [mut x, mut y, mut w, mut h] = dims(&n["box"]);
    let tr = transform(n, n["flip_h"] == true, n["flip_v"] == true);
    let Some(uri) = n["data_uri"].as_str() else {
        let s = num(&n["scale"]);
        return format!(
            r##"<g{tr}><rect x="{x:?}" y="{y:?}" width="{w:?}" height="{h:?}" fill="#E5E7EB" stroke="#9CA3AF"/><text x="{:?}" y="{:?}" font-size="{:?}" fill="#374151">Image unavailable</text></g>"##,
            x + 8. * s,
            y + 20. * s,
            14. * s
        );
    };
    let mut clip = String::new();
    let crop = &n["src_rect"];
    if crop.as_object().is_some_and(|m| !m.is_empty()) {
        let [l, t, r, b] = ["l", "t", "r", "b"].map(|k| num(&crop[k]).clamp(0., 1.));
        let id = format!("clip-{}", defs.len() + 1);
        defs.push(format!(r#"<clipPath id="{id}"><rect x="{x:.3}" y="{y:.3}" width="{w:.3}" height="{h:.3}"/></clipPath>"#));
        clip = format!(r#" clip-path="url(#{id})""#);
        w /= (1. - l - r).max(0.001);
        h /= (1. - t - b).max(0.001);
        x -= l * w;
        y -= t * h;
    }
    format!(
        r#"<g{tr}{clip}><image x="{x:.3}" y="{y:.3}" width="{w:.3}" height="{h:.3}" href="{}" preserveAspectRatio="none" opacity="{:.3}"/></g>"#,
        attr(uri),
        val(&n["opacity"], 1.)
    )
}
fn table_svg(n: &Value, defs: &mut Vec<String>) -> String {
    let [x0, mut y, _, _] = dims(&n["box"]);
    let (cols, rows) = (array(&n["columns"]), array(&n["rows"]));
    let mut result = String::new();
    for (i, row) in rows.iter().enumerate() {
        let mut x = x0;
        for (j, col) in cols.iter().enumerate() {
            let cell = &n["cells"][i][j];
            if cell["merged"] != true {
                let w = cols
                    .iter()
                    .skip(j)
                    .take(cell["grid_span"].as_u64().unwrap_or(1) as usize)
                    .map(num)
                    .sum();
                let h = rows
                    .iter()
                    .skip(i)
                    .take(cell["row_span"].as_u64().unwrap_or(1) as usize)
                    .map(num)
                    .sum();
                let color = if cell["fill"].is_null() {
                    "#FFFFFF".to_string()
                } else {
                    paint(&cell["fill"], [x, y, w, h], defs, "cell")
                };
                let (color, alpha) = rgba(&color);
                result += &format!(
                    r##"<rect x="{x:.3}" y="{y:.3}" width="{w:.3}" height="{h:.3}" fill="{}" fill-opacity="{alpha:.3}" stroke="#6B7280" stroke-width="0.8"/>"##,
                    attr(&color)
                );
                result += &text_svg(&cell["text"], x, y, w);
            }
            x += num(col);
        }
        y += num(row);
    }
    result
}
// Format chart labels with six significant digits, switching notation after
// rounding, with a sign and at least two digits in the exponent.
fn chart_number(value: f64) -> String {
    let text = format!("{value:.5e}");
    let Some((mantissa, exp)) = text.split_once('e') else {
        return text;
    };
    let exponent = exp.parse::<i32>().unwrap_or_default();
    let trim = |s: &str| s.trim_end_matches('0').trim_end_matches('.').to_string();
    if !(-4..6).contains(&exponent) {
        return format!("{}e{exponent:+03}", trim(mantissa));
    }
    let decimal_places = (5 - exponent) as usize;
    if decimal_places == 0 {
        return format!("{value:.0}");
    }
    trim(&format!("{value:.decimal_places$}"))
}
fn capped_size(cap: u32, size: f64) -> String {
    if size >= cap as f64 {
        cap.to_string()
    } else {
        format!("{size:?}")
    }
}
fn chart_svg(n: &Value) -> String {
    let [x, y, w, h] = dims(&n["box"]);
    let chart = &n["chart"];
    let series = array(&chart["series"]);
    let kind = chart["kind"].as_str().unwrap_or("unknown");
    let palette = |i: usize| {
        let colors = super::charts::CHART_PALETTE;
        format!("#{}", colors[i % colors.len()])
    };
    let colors = series
        .iter()
        .enumerate()
        .map(|(i, v)| v["color"].as_str().map(attr).unwrap_or_else(|| palette(i)))
        .collect::<Vec<_>>();
    let mut output = format!(
        r##"<rect x="{x:.3}" y="{y:.3}" width="{w:.3}" height="{h:.3}" fill="#FFFFFF" stroke="#A0A0A0"/>"##
    );
    if !txt(&chart["title"]).is_empty() {
        output += &format!(
            r#"<text x="{:.3}" y="{:.3}" text-anchor="middle" font-size="14" font-weight="700">{}</text>"#,
            x + w / 2.,
            y + 20.,
            attr(txt(&chart["title"]))
        )
    }
    let values = series
        .iter()
        .flat_map(|s| array(&s["values"]))
        .filter_map(Value::as_f64)
        .filter(|v| v.is_finite())
        .collect::<Vec<_>>();
    let min = values.iter().copied().fold(0f64, f64::min);
    let max = values.iter().copied().fold(0f64, f64::max);
    let span = if min == max { 1. } else { max - min };
    let baseline = y + h * (0.16 + 0.72 * max / span);
    let count = series
        .iter()
        .map(|s| array(&s["values"]).len())
        .max()
        .unwrap_or_default()
        .max(1);
    let plot_x = x + w * 0.1;
    let plot_w = w * 0.8;
    let cw = plot_w / count as f64;
    let labels = series
        .first()
        .map(|s| array(&s["categories"]))
        .unwrap_or_default();
    let name = |s: &Value| attr(txt(&s["name"]));
    let labels_on = chart["data_labels"] == true;
    let legend = chart["legend"] == true;
    let line = |k: &str| matches!(k, "line" | "line3D" | "area" | "area3D" | "scatter");
    let bar = |k: &str| matches!(k, "bar" | "column" | "bar3D" | "unknown");
    if kind == "bar"
        && !series.is_empty()
        && series
            .iter()
            .all(|s| s["kind"].as_str().unwrap_or(kind) == "bar")
    {
        let row = h * 0.72 / count as f64;
        let thickness = row * 0.8 / series.len() as f64;
        let origin = x + w * 0.24;
        let range = w * 0.70;
        let zero = origin - min / span * range;
        let top = y + 0.16 * h;
        let fs = capped_size(12, row * 0.6);
        for (i, label) in labels.iter().enumerate() {
            output += &format!(
                r#"<text x="{:?}" y="{:?}" text-anchor="end" font-size="{fs}">{}</text>"#,
                origin - 4.,
                top + (i as f64 + 0.5) * row,
                attr(txt(label))
            )
        }
        for (i, item) in series.iter().enumerate() {
            let color = &colors[i];
            for (j, v) in array(&item["values"]).iter().enumerate() {
                let Some(v) = v.as_f64() else { continue };
                let end = zero + v / span * range;
                let dy = top + (j as f64 + 0.1) * row + i as f64 * thickness;
                output += &format!(
                    r#"<rect x="{:?}" y="{dy:?}" width="{:?}" height="{thickness:?}" fill="{color}"/>"#,
                    zero.min(end),
                    (end - zero).abs()
                );
                if labels_on {
                    output += &format!(
                        r#"<text x="{end:?}" y="{:?}" font-size="{}">{}</text>"#,
                        dy + thickness * 0.8,
                        capped_size(10, thickness),
                        chart_number(v)
                    )
                }
            }
            if legend && !name(item).is_empty() {
                output += &format!(
                    r#"<text x="{:?}" y="{:?}" fill="{color}" text-anchor="middle" font-size="{fs}">{}</text>"#,
                    origin + (i as f64 + 0.5) * range / series.len() as f64,
                    y + h - 3.,
                    name(item)
                )
            }
        }
        output += &format!(
            r##"<line x1="{zero:?}" x2="{zero:?}" y1="{top:?}" y2="{:?}" stroke="#A0A0A0"/>"##,
            top + count as f64 * row
        );
        return output;
    }
    if matches!(kind, "pie" | "pie3D" | "doughnut") && !values.is_empty() {
        let item = &series[0];
        let (cx, cy) = (x + w / 2., y + h / 2.);
        let radius = w.min(h) * 0.35;
        let mut angle = -std::f64::consts::FRAC_PI_2;
        let total = array(&item["values"])
            .iter()
            .filter_map(Value::as_f64)
            .filter(|v| *v > 0.)
            .sum::<f64>()
            .max(f64::MIN_POSITIVE);
        let color = |i: usize| {
            item["point_colors"][i.to_string()]
                .as_str()
                .map(attr)
                .unwrap_or_else(|| palette(i))
        };
        for (i, value) in array(&item["values"]).iter().enumerate() {
            let Some(v) = value.as_f64().filter(|v| *v > 0.) else {
                continue;
            };
            let mut sweep = v / total * std::f64::consts::TAU;
            if sweep >= std::f64::consts::TAU {
                sweep = std::f64::consts::TAU - 0.00001;
            }
            let (x1, y1) = (cx + radius * angle.cos(), cy + radius * angle.sin());
            let mid = angle + sweep / 2.;
            angle += sweep;
            let (x2, y2) = (cx + radius * angle.cos(), cy + radius * angle.sin());
            output += &format!(
                r#"<path d="M {cx:?} {cy:?} L {x1:?} {y1:?} A {radius:?} {radius:?} 0 {} 1 {x2:?} {y2:?} Z" fill="{}"/>"#,
                i32::from(sweep > std::f64::consts::PI),
                color(i)
            );
            if labels_on {
                output += &format!(
                    r#"<text x="{:?}" y="{:?}" text-anchor="middle" font-size="{}" fill="white">{}</text>"#,
                    cx + radius * 0.75 * mid.cos(),
                    cy + radius * 0.75 * mid.sin(),
                    capped_size(12, radius / 5.),
                    chart_number(v)
                )
            }
        }
        if kind == "doughnut" {
            output += &format!(
                r#"<circle cx="{cx:?}" cy="{cy:?}" r="{:?}" fill="white"/>"#,
                radius / 2.
            )
        }
        if legend && !labels.is_empty() {
            let width = w * 0.94 / labels.len() as f64;
            let max_chars = labels
                .iter()
                .map(|label| txt(label).chars().count())
                .max()
                .unwrap_or_default()
                .max(1);
            let fs = 12f64.min(h * 0.08).min(width / max_chars as f64 * 1.4);
            for (i, label) in labels.iter().enumerate() {
                let x = x + w * 0.03 + i as f64 * width;
                let y = y + h - 3.;
                output += &format!(
                    r#"<rect x="{x:?}" y="{:?}" width="{:?}" height="{:?}" fill="{}"/><text x="{:?}" y="{:?}" font-size="{}">{}</text>"#,
                    y - fs,
                    fs * 0.65,
                    fs * 0.65,
                    color(i),
                    x + fs,
                    y - fs * 0.2,
                    capped_size(12, fs),
                    attr(txt(label))
                )
            }
        }
        return output;
    }
    let is_bar = series
        .iter()
        .any(|s| bar(s["kind"].as_str().unwrap_or(kind)));
    if !series.is_empty() && (line(kind) || bar(kind)) {
        let fs = (cw / 4.).min(h / 14.).clamp(5., 12.);
        for (i, label) in labels.iter().enumerate() {
            let px = if is_bar {
                plot_x + cw * (i as f64 + 0.5)
            } else {
                plot_x + i as f64 / (labels.len() - 1).max(1) as f64 * plot_w
            };
            output += &format!(
                r#"<text x="{px:.3}" y="{:.3}" text-anchor="middle" font-size="{fs:.2}">{}</text>"#,
                y + h * 0.88 + fs,
                attr(txt(label))
            );
        }
        if legend && h >= 130. {
            let names = series
                .iter()
                .map(|item| txt(&item["name"]))
                .filter(|n| !n.is_empty())
                .collect::<Vec<_>>();
            let longest = names
                .iter()
                .map(|n| n.chars().count())
                .max()
                .unwrap_or_default();
            let fs = (plot_w / (longest * names.len()).max(1) as f64 * 1.4).clamp(5., 12.);
            for (i, s) in series.iter().enumerate() {
                if !name(s).is_empty() {
                    output += &format!(
                        r#"<text x="{:.3}" y="{:.3}" fill="{}" text-anchor="middle" font-size="{fs:.2}">{}</text>"#,
                        plot_x + (i as f64 + 0.5) * plot_w / series.len() as f64,
                        y + h - 3.,
                        colors[i],
                        name(s)
                    )
                }
            }
        }
        output += &format!(
            r##"<line x1="{plot_x:.3}" x2="{:.3}" y1="{baseline:.3}" y2="{baseline:.3}" stroke="#A0A0A0"/>"##,
            plot_x + plot_w
        );
    }
    let finite_x = series
        .iter()
        .filter(|s| s["kind"].as_str().unwrap_or(kind) == "scatter")
        .flat_map(|s| array(&s["x_values"]).iter().zip(array(&s["values"])))
        .filter(|(_, v)| v.is_number())
        .filter_map(|(v, _)| v.as_f64())
        .collect::<Vec<_>>();
    let xmin = finite_x.iter().copied().fold(f64::INFINITY, f64::min);
    let xmax = finite_x.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let mut lines = String::new();
    for (i, s) in series.iter().enumerate() {
        let k = s["kind"].as_str().unwrap_or(kind);
        let color = &colors[i];
        let values = array(&s["values"]);
        if bar(k) {
            let gap = cw / 8.;
            let bw = ((cw - gap) / series.len().max(1) as f64).max(0.5);
            for (j, v) in values.iter().enumerate() {
                let Some(v) = v.as_f64() else { continue };
                let bh = v.abs() / span * (h * 0.72);
                let px = plot_x + j as f64 * cw + gap / 2. + i as f64 * bw;
                let py = baseline - if v >= 0. { bh } else { 0. };
                output += &format!(
                    r#"<rect x="{px:.3}" y="{py:.3}" width="{bw:.3}" height="{bh:.3}" fill="{color}"/>"#
                );
                if labels_on {
                    output += &format!(
                        r#"<text x="{:.3}" y="{:.3}" text-anchor="middle" font-size="{:.2}">{}</text>"#,
                        px + bw / 2.,
                        py - 4.,
                        10f64.min(bw / 2.),
                        chart_number(v)
                    )
                }
            }
        } else if line(k) {
            let mut groups = vec![Vec::<String>::new()];
            for (j, v) in values.iter().enumerate() {
                let Some(v) = v.as_f64() else {
                    if !groups.last().unwrap().is_empty() {
                        groups.push(vec![])
                    }
                    continue;
                };
                let mut frac = j as f64 / (values.len() - 1).max(1) as f64;
                if k == "scatter" && s["x_values"].is_array() {
                    let Some(xv) = s["x_values"][j].as_f64() else {
                        continue;
                    };
                    frac = if xmin == xmax {
                        0.5
                    } else {
                        (xv - xmin) / (xmax - xmin)
                    }
                }
                let (px, py) = (x + w * (0.1 + 0.8 * frac), baseline - v / span * h * 0.72);
                groups.last_mut().unwrap().push(format!("{px:.3},{py:.3}"));
                if labels_on {
                    lines += &format!(
                        r#"<text x="{px:.3}" y="{:.3}" text-anchor="middle" font-size="10">{}</text>"#,
                        py - 5.,
                        chart_number(v)
                    )
                }
            }
            for group in groups.into_iter().filter(|v| !v.is_empty()) {
                let points = group.join(" ");
                if k.starts_with("area") {
                    let first = group[0].split(',').next().unwrap();
                    let last = group.last().unwrap().split(',').next().unwrap();
                    lines += &format!(
                        r#"<polygon points="{first},{baseline:.3} {points} {last},{baseline:.3}" fill="{color}" fill-opacity="0.5"/>"#
                    );
                }
                lines += &format!(
                    r#"<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>"#
                );
            }
        }
    }
    if !is_bar && !line(kind) {
        output += &format!(
            r#"<text x="{:?}" y="{:?}" font-size="14">{} chart</text>"#,
            x + 8.,
            y + 40.,
            attr(kind)
        )
    }
    output + &lines
}
fn svg_node(n: &Value, defs: &mut Vec<String>, fh: bool, fv: bool) -> String {
    let (horiz, vert) = (n["flip_h"] == true, n["flip_v"] == true);
    let tr = transform(n, horiz, vert);
    let opacity = val(&n["opacity"], 1.);
    let [x, y, w, h] = dims(&n["box"]);
    let content = match txt(&n["type"]) {
        "shape" | "text" | "connector" => return shape_svg(n, defs, fh, fv),
        "picture" => return picture_svg(n, defs),
        "table" => table_svg(n, defs),
        "chart" => chart_svg(n),
        "group" => {
            let mut contents = String::new();
            for child in array(&n["children"]) {
                contents += &svg_node(child, defs, fh ^ horiz, fv ^ vert)
            }
            let mapping = if n["child_box"].is_object() {
                let [x0, y0, w0, h0] = dims(&n["child_box"]);
                format!(
                    r#" transform="translate({x:?} {y:?}) scale({:?} {:?}) translate({:?} {:?})""#,
                    w / w0,
                    h / h0,
                    -x0,
                    -y0
                )
            } else {
                String::new()
            };
            format!("<g{mapping}>{contents}</g>")
        }
        _ => {
            let s = num(&n["scale"]);
            return format!(
                r##"<g{tr}><rect x="{x:?}" y="{y:?}" width="{w:?}" height="{h:?}" fill="#F3F4F6" stroke="#9CA3AF"/><text x="{:?}" y="{:?}" font-size="{:?}" fill="#4B5563">{}</text></g>"##,
                x + 4. * s,
                y + 16. * s,
                12. * s,
                attr(n["kind"].as_str().unwrap_or("unsupported"))
            );
        }
    };
    format!(r#"<g{tr} opacity="{opacity:?}">{content}</g>"#)
}
fn svg_tree(tree: &Value) -> String {
    let mut defs = vec![];
    let width = tree["size"]["width"].as_i64().unwrap_or(1);
    let height = num(&tree["size"]["height"]);
    let bg = paint(
        &tree["background"],
        [0., 0., width as f64, height],
        &mut defs,
        "background",
    );
    let mut content = format!(
        r#"<rect width="100%" height="100%" {}/>"#,
        style(Some(&bg), &Value::Null, "none", 1.)
    );
    for node in array(&tree["nodes"]) {
        content += &svg_node(node, &mut defs, false, false)
    }
    let definitions = if defs.is_empty() {
        String::new()
    } else {
        format!("<defs>{}</defs>", defs.join(""))
    };
    let h = height.round_ties_even().max(1.);
    format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{width}" height="{h:.0}" viewBox="0 0 {width} {height:?}">{definitions}{content}</svg>"#
    )
}
pub fn render_svg(
    document: &PptxDocument,
    slide_index: usize,
    fit_width_px: i64,
) -> Result<String, String> {
    Ok(svg_tree(&build_render_slide(
        document,
        slide_index,
        fit_width_px,
    )?))
}
pub fn render_png(
    document: &PptxDocument,
    slide_index: usize,
    fit_width_px: i64,
) -> Result<Vec<u8>, String> {
    let tree = build_render_slide(document, slide_index, fit_width_px)?;
    let h = num(&tree["size"]["height"]).round_ties_even().max(1.) as i64;
    if fit_width_px.max(h) > 8192 || fit_width_px * h > 16_777_216 {
        return Err("PNG preview is too large; request a smaller width".into());
    }
    let svg = svg_tree(&tree);
    let mut options = usvg::Options::default();
    if svg.contains("<text") {
        options.fontdb = FONTS.clone();
        options.font_family = "sans-serif".into()
    }
    // Never resolve an SVG's URL as a local file. Package images are data URIs.
    options.image_href_resolver.resolve_string = Box::new(|_, _| None);
    let image = usvg::Tree::from_data(svg.as_bytes(), &options).map_err(|e| e.to_string())?;
    let mut canvas =
        tiny_skia::Pixmap::new(fit_width_px as u32, h as u32).ok_or("cannot allocate preview")?;
    canvas.fill(tiny_skia::Color::WHITE);
    resvg::render(
        &image,
        tiny_skia::Transform::identity(),
        &mut canvas.as_mut(),
    );
    canvas.encode_png().map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glyph_coverage_is_lazy_face_specific_and_checks_collisions() {
        let face = GlyphCoverage::default();
        assert!(!face.missing('A', |_| panic!("ASCII has no fallback")));
        assert!(face.0.get().is_none());
        assert!(!face.missing('Ж', |_| false));
        assert!(!face.missing('Ж', |_| panic!("known glyph")));
        assert!(GlyphCoverage::default().missing('Ж', |_| true));
        let collision = char::from_u32('Ж' as u32 + 4096).unwrap();
        assert!(face.missing(collision, |_| true));
        assert!(face.missing(collision, |_| panic!("known missing glyph")));
        assert!(!face.missing('Ж', |_| false));
        assert!(face.missing('\u{10ffff}', |_| true));
        assert!(face.missing('\u{10ffff}', |_| panic!("non-BMP hit")));
    }

    #[test]
    fn text_uses_default_insets_merged_runs_and_between_character_spacing() {
        let line = |text: &str, spacing: f64| {
            let body: TextBody = serde_json::from_value(json!({
                "paragraphs": [{"runs":[
                    {"text":"A","letter_spacing":spacing},
                    {"text":text,"letter_spacing":spacing}
                ]}]
            }))
            .unwrap();
            layout(Some(&body), 900., 100., 1.)
        };
        let spaced = line("BC", 1.5);
        assert_eq!(spaced["insets"], json!({"l":9.6,"r":9.6,"t":4.8,"b":4.8}));
        assert_eq!(array(&spaced["lines"][0]["runs"]).len(), 1);
        assert_eq!(spaced["lines"][0]["runs"][0]["text"], "ABC");
        let width = |s: &Value| num(&s["lines"][0]["width"]);
        assert!((width(&spaced) - width(&line("BC", 0.)) - 4.).abs() < 1e-8);
        assert_eq!(width(&line("", 1.5)), width(&line("", 0.)));
    }

    #[test]
    fn stroke_patterns_scale_and_clip_the_final_dash() {
        let pattern = stroke_dashes(&json!({"width":1.5,"dash":"dashDot"}));
        assert_eq!(pattern, [6., 4.5, 1.5, 4.5]);
        assert_eq!(
            dashed_line(2., 3., 11., 0., &pattern).unwrap(),
            "M 2.000 3.000 L 8.000 3.000 M 12.500 3.000 L 13.000 3.000"
        );
        assert_eq!(dashed_line(2., 3., 0., 0., &pattern).as_deref(), Some(""));
        assert_eq!(dashed_line(0., 0., 1., 1., &[]), None);
    }

    #[test]
    fn table_draws_missing_cells_and_merged_bounds_with_grid_stroke() {
        let table = json!({"box":{"x":1,"y":2},"columns":[8,12],"rows":[4,6],
            "cells":[[{"grid_span":2},{"merged":true}]]});
        let svg = table_svg(&table, &mut vec![]);
        assert_eq!(svg.matches("<rect ").count(), 3);
        assert_eq!(
            svg.matches(r##"stroke="#6B7280" stroke-width="0.8""##)
                .count(),
            3
        );
        assert!(svg.contains(r##"width="20.000" height="4.000" fill="#FFFFFF""##));
    }

    #[test]
    fn pattern_tile_matches_drawingml_density_and_diagonals() {
        for (preset, count) in [
            ("pct5", 3),
            ("pct25", 16),
            ("pct70", 45),
            ("pct90", 58),
            ("cross", 15),
            ("diagCross", 16),
        ] {
            let tile = pattern_tile(&json!({"preset":preset,"fg":"#31194780","bg":"#DEDEDE"}));
            assert_eq!(tile.dimensions(), (8, 8));
            assert_eq!(
                tile.pixels().filter(|p| p.0 == [49, 25, 71, 128]).count(),
                count
            );
        }
    }

    #[test]
    fn chart_labels_use_six_significant_digits_and_escape_quotes() {
        for (n, label) in [
            (0., "0"),
            (-3.125, "-3.125"),
            (1.23456789, "1.23457"),
            (123400., "123400"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
            (999999.9, "1e+06"),
        ] {
            assert_eq!(chart_number(n), label);
        }
        let node = json!({"box":{"x":0,"y":0,"width":200,"height":120},
            "chart":{"kind":"column","title":"A & \"B\"","legend":true,"data_labels":true,
            "series":[{"name":"hidden legend","categories":["Q1"],"values":[1.23456789]}]}});
        let svg = chart_svg(&node);
        assert!(svg.contains("A &amp; &quot;B&quot;"));
        assert!(!svg.contains("hidden legend"));
        assert!(svg.contains(">1.23457</text>"));
    }
}
