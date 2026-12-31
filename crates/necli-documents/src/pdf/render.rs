use super::{
    layout::{ExtractedPage, PdfPage, Query},
    pages::Geometry,
    preview::bounds,
};
use hayro::{
    hayro_interpret::{
        font::GlyphRun, interpret_page, BlendMode, ClipPath, Context, Device, DrawMode, DrawProps,
        Image, ImageData, ImageDrawProps, InterpreterCache, InterpreterSettings, Paint, SoftMask,
    },
    hayro_syntax::{page::Page, Pdf},
    kurbo::{BezPath, Rect, Shape},
};
use image::{codecs::png::PngEncoder, ExtendedColorType, ImageEncoder};
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    path::Path,
    sync::{Arc, Mutex},
};

#[derive(Default)]
pub(super) struct Warnings(Arc<Mutex<BTreeSet<String>>>);
impl Warnings {
    pub fn settings(&self) -> InterpreterSettings {
        let saved = self.0.clone();
        InterpreterSettings {
            warning_sink: Arc::new(move |w| {
                saved.lock().unwrap().insert(format!("{w:?}"));
            }),
            ..Default::default()
        }
    }
    pub fn take(&self) -> Vec<String> {
        std::mem::take(&mut *self.0.lock().unwrap())
            .into_iter()
            .collect()
    }
}

#[derive(Default)]
pub struct Options<'a> {
    pub text: bool,
    pub details: bool,
    pub hidden: bool,
    pub strict: bool,
    pub ocr: Option<&'a str>,
    pub query: Option<&'a str>,
    pub matches_only: bool,
    pub physical: bool,
}

#[derive(Default)]
struct PageContent {
    layout: Option<PdfPage>,
    target: Option<usize>,
    detailed: bool,
    clips: Vec<Rect>,
    groups: Vec<bool>,
    has_text: bool,
    image_area: f64,
    overflow: bool,
    list: Vec<Value>,
    output: Option<Result<Vec<u8>, String>>,
}

fn encode(
    data: ImageData,
    alpha: Option<hayro::hayro_interpret::LumaData>,
) -> Result<Vec<u8>, String> {
    let (width, height) = (data.width(), data.height());
    let (bytes, mut color) = match data {
        ImageData::Rgb(rgb) => (rgb.data, ExtendedColorType::Rgb8),
        ImageData::Luma(gray) => (gray.data, ExtendedColorType::L8),
    };
    let pixels = if let Some(alpha) = alpha {
        if (width, height) != (alpha.width, alpha.height) {
            return Err("Image mask dimensions differ from image".into());
        }
        let channels = color.channel_count() as usize;
        let mut pixels = Vec::with_capacity(bytes.len() + alpha.data.len());
        for (pixel, a) in bytes.chunks_exact(channels).zip(alpha.data) {
            pixels.extend_from_slice(pixel);
            pixels.push(a);
        }
        color = if channels == 1 {
            ExtendedColorType::La8
        } else {
            ExtendedColorType::Rgba8
        };
        pixels
    } else {
        bytes
    };
    let mut png = Vec::new();
    PngEncoder::new(&mut png)
        .write_image(&pixels, width, height, color)
        .map_err(|e| e.to_string())?;
    Ok(png)
}

impl PageContent {
    fn clip(&self) -> Rect {
        self.clips.last().copied().unwrap_or_default()
    }
    fn transparent(&self) -> bool {
        self.groups.last() == Some(&true)
    }
    fn hidden(&self, props: &DrawProps<'_>, mode: &DrawMode) -> bool {
        self.transparent()
            || matches!(mode, DrawMode::Invisible)
            || matches!(&props.paint,Paint::Color(c) if c.to_rgba().to_rgba8()[3]==0)
    }
}

impl Device<'_> for PageContent {
    fn draw_path(&mut self, path: &BezPath, props: DrawProps<'_>, mode: &DrawMode) {
        if self.layout.is_none() || self.hidden(&props, mode) {
            return;
        }
        let clip = self.clip();
        if let Some(layout) = &mut self.layout {
            layout.path(path, props, mode, clip);
        }
    }
    fn push_clip_path(&mut self, path: &ClipPath) {
        self.push_clip_rect(&path.path.bounding_box());
    }
    fn push_clip_rect(&mut self, rect: &Rect) {
        self.clips.push(self.clip().intersect(*rect))
    }
    fn push_transparency_group(
        &mut self,
        alpha: f32,
        _: Option<SoftMask<'_>>,
        _: BlendMode,
        _: bool,
        _: bool,
    ) {
        self.groups.push(alpha <= 0. || self.transparent());
    }
    fn draw_glyph_run(&mut self, run: &GlyphRun<'_, '_>, props: DrawProps<'_>, mode: &DrawMode) {
        let hidden = self.hidden(&props, mode);
        let clip = self.clip();
        if let Some(layout) = &mut self.layout {
            self.has_text |= layout.glyphs(run, props, mode, hidden, clip);
        } else if !hidden && !run.glyphs().is_empty() {
            self.has_text = true;
        }
    }
    fn pop_clip(&mut self) {
        self.clips.pop();
    }
    fn pop_transparency_group(&mut self) {
        self.groups.pop();
    }
    fn draw_image(&mut self, image: Image<'_, '_>, props: ImageDrawProps<'_>) {
        let (w, h) = (image.width(), image.height());
        let rect = props
            .transform
            .transform_rect_bbox(Rect::new(0., 0., w.into(), h.into()));
        let visible = rect.intersect(self.clip());
        if self.transparent() || visible.area() <= 0. {
            return;
        }
        self.image_area += visible.area();
        if self.list.len() >= 10000 {
            self.overflow = true;
            return;
        }
        let index = self.list.len() + 1;
        let mut entry = json!({"image":index,"width":w,"height":h});
        if self.detailed {
            let id = match &image {
                Image::Raster(r) => r.stream().obj_id(),
                Image::Stencil(s) => s.stream().obj_id(),
            };
            if id.obj_number != 0 {
                entry["object"] = json!([id.obj_number, id.gen_number]);
            }
            entry["bbox"] = json!(bounds(rect));
            entry["visible"] = json!(bounds(visible));
            entry["transform"] = json!(props.transform.as_coeffs());
        }
        if matches!(image, Image::Stencil(_)) {
            entry["mask"] = true.into();
        }
        self.list.push(entry);
        if self.target != Some(index) {
            return;
        }
        if u64::from(w) * u64::from(h) > 32_000_000 {
            self.output = Some(Err("Image exceeds 32 megapixels".into()));
            return;
        }
        self.output = Some(Err(format!("Could not decode image {index}")));
        match image {
            Image::Raster(r) => {
                r.with_rgba(|data, alpha| self.output = Some(encode(data, alpha)), None)
            }
            Image::Stencil(s) => s.with_stencil(
                |mask, _| self.output = Some(encode(ImageData::Luma(mask), None)),
                None,
            ),
        }
    }
}

pub fn image(path: &Path, number: u32, index: usize) -> Result<Vec<u8>, String> {
    let reader = Reader::open(path)?;
    let result = reader.content(
        number,
        &InterpreterCache::new(),
        PageContent {
            target: Some(index),
            ..Default::default()
        },
        &Warnings::default(),
    )?;
    result.output.unwrap_or_else(|| {
        Err(format!(
            "Cannot extract image {index} on page {number} ({} images)",
            result.list.len()
        ))
    })
}

pub(super) struct Reader {
    pub doc: lopdf::Document,
    pdf: Pdf,
    pub ids: Vec<lopdf::ObjectId>,
}

impl Reader {
    pub fn open(path: &Path) -> Result<Self, String> {
        let bytes = super::bytes(path)?;
        let doc = super::parse(path, &bytes)?;
        Self::new(doc, bytes)
    }
    pub fn new(doc: lopdf::Document, bytes: Vec<u8>) -> Result<Self, String> {
        let pdf = Pdf::new(bytes).map_err(|e| e.to_string())?;
        let ids = doc.page_iter().collect::<Vec<_>>();
        if ids.len() != pdf.pages().len() {
            return Err("Inconsistent PDF page tree".into());
        }
        Ok(Self { doc, pdf, ids })
    }
    pub fn page(&self, number: u32) -> Result<&Page<'_>, String> {
        self.pdf
            .pages()
            .get((number as usize).wrapping_sub(1))
            .ok_or_else(|| format!("Page {number} outside 1..={}", self.ids.len()))
    }
    fn content<'a>(
        &'a self,
        number: u32,
        cache: &InterpreterCache<'a>,
        mut result: PageContent,
        warnings: &Warnings,
    ) -> Result<PageContent, String> {
        let page = self.page(number)?;
        let geom = Geometry::new(&self.doc, self.ids[number as usize - 1])?;
        result.clips.push(geom.viewport());
        let mut ctx = Context::new(
            geom.to_pdf().inverse(),
            geom.viewport(),
            cache,
            page.xref(),
            warnings.settings(),
        );
        interpret_page(page, &mut ctx, &mut result);
        Ok(result)
    }
    pub fn visit(
        &self,
        numbers: Option<&[u32]>,
        opts: &Options<'_>,
        mut visit: impl FnMut(u32, lopdf::ObjectId, Vec<Value>, ExtractedPage) -> Result<bool, String>,
    ) -> Result<(), String> {
        let cache = InterpreterCache::new();
        let query = opts.query.map(Query::new).transpose()?;
        let selected = numbers
            .map(|nums| super::select(&self.ids, nums))
            .transpose()?;
        for (i, &id) in selected.as_deref().unwrap_or(&self.ids).iter().enumerate() {
            let number = numbers.map_or(i as u32 + 1, |nums| nums[i]);
            let warnings = Warnings::default();
            let result = self.content(
                number,
                &cache,
                PageContent {
                    layout: opts.text.then(|| PdfPage::new(opts.hidden)),
                    detailed: opts.details,
                    ..Default::default()
                },
                &warnings,
            );
            let result = match result {
                Ok(r) => r,
                Err(e) if opts.strict => return Err(format!("Page {number}: {e}")),
                Err(e) => {
                    if !visit(
                        number,
                        id,
                        vec![],
                        ExtractedPage {
                            warnings: vec![e],
                            ..Default::default()
                        },
                    )? {
                        break;
                    }
                    continue;
                }
            };
            let mut page = result
                .layout
                .map(|l| l.finish(opts, query.as_ref()))
                .unwrap_or_default();
            page.scan = !result.has_text && result.image_area > result.clips[0].area() * 0.5;
            if result.overflow {
                page.warnings.push("Image count limit reached".into());
            }
            if let Some(lang) = opts.ocr {
                match self.ocr(number, lang, &warnings) {
                    Ok(words) => page.add_ocr(words, query.as_ref(), opts.matches_only),
                    Err(e) => page.warnings.push(e),
                }
            }
            page.warnings.extend(warnings.take());
            if opts.strict && !page.warnings.is_empty() {
                return Err(format!("Page {number}: {}", page.warnings.join(", ")));
            }
            if !visit(number, id, result.list, page)? {
                break;
            }
        }
        Ok(())
    }
}
