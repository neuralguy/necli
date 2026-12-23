use super::layout::{ExtractedPage, PdfPage};
use hayro::{
    hayro_interpret::{
        font::GlyphRun, interpret_page, BlendMode, ClipPath, Context, Device, DrawMode, DrawProps,
        Image, ImageData, ImageDrawProps, InterpreterCache, RectExt, SoftMask,
    },
    hayro_syntax::{page::Page, Pdf},
    kurbo::{Affine, BezPath},
    vello_cpu::color::palette::css::WHITE,
    PixmapSettings, RenderCache,
};
use image::{codecs::png::PngEncoder, ExtendedColorType, ImageEncoder};
use serde_json::{json, Value};
use std::path::Path;

fn load(path: &Path) -> Result<Pdf, String> {
    Pdf::new(std::fs::read(path).map_err(|e| e.to_string())?).map_err(|e| e.to_string())
}

fn page(pdf: &Pdf, number: u32) -> Result<&Page<'_>, String> {
    pdf.pages()
        .get((number as usize).wrapping_sub(1))
        .ok_or_else(|| format!("Page {number} outside 1..={}", pdf.pages().len()))
}

pub fn png(path: &Path, number: u32, width: u32) -> Result<Vec<u8>, String> {
    let pdf = load(path)?;
    let page = page(&pdf, number)?;
    let (w, h) = page.render_dimensions();
    let scale = width as f32 / w;
    let height = (h * scale).round();
    if !(1.0..=16384.0).contains(&height) || width as f32 * height > 32_000_000.0 {
        return Err("Preview exceeds the supported dimensions, choose a smaller width".into());
    }
    let settings = PixmapSettings {
        x_scale: scale.next_up(),
        y_scale: (height / h).next_up(),
        bg_color: WHITE,
    };
    hayro::render(
        page,
        &RenderCache::new(),
        &Default::default(),
        &Default::default(),
        &settings,
    )
    .into_png()
    .map_err(|e| e.to_string())
}

#[derive(Default)]
struct PageContent {
    layout: Option<PdfPage>,
    target: Option<usize>,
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

impl Device<'_> for PageContent {
    fn draw_path(&mut self, path: &BezPath, props: DrawProps<'_>, _: &DrawMode) {
        if let Some(layout) = &mut self.layout {
            layout.path(path, props);
        }
    }
    fn push_clip_path(&mut self, _: &ClipPath) {}
    fn push_transparency_group(
        &mut self,
        _: f32,
        _: Option<SoftMask<'_>>,
        _: BlendMode,
        _: bool,
        _: bool,
    ) {
    }
    fn draw_glyph_run(&mut self, run: &GlyphRun<'_, '_>, props: DrawProps<'_>, _: &DrawMode) {
        if let Some(layout) = &mut self.layout {
            layout.glyphs(run, props);
        }
    }
    fn pop_clip(&mut self) {}
    fn pop_transparency_group(&mut self) {}
    fn draw_image(&mut self, image: Image<'_, '_>, _: ImageDrawProps<'_>) {
        let Image::Raster(image) = image else { return };
        let index = self.list.len() + 1;
        let (w, h) = (image.width(), image.height());
        self.list.push(json!({"image":index,"width":w,"height":h}));
        if self.target == Some(index) {
            if u64::from(w) * u64::from(h) > 32_000_000 {
                self.output = Some(Err("Image exceeds 32 megapixels".into()));
                return;
            }
            image.with_rgba(|data, alpha| self.output = Some(encode(data, alpha)), None);
        }
    }
}

fn content<'a>(
    page: &Page<'a>,
    cache: &InterpreterCache<'a>,
    mut result: PageContent,
) -> PageContent {
    let mut context = Context::new(
        Affine::IDENTITY,
        page.media_box().to_kurbo(),
        cache,
        page.xref(),
        Default::default(),
    );
    interpret_page(page, &mut context, &mut result);
    result
}

pub fn image(path: &Path, number: u32, index: usize) -> Result<Vec<u8>, String> {
    let pdf = load(path)?;
    let pictures = content(
        page(&pdf, number)?,
        &InterpreterCache::new(),
        PageContent {
            target: Some(index),
            ..Default::default()
        },
    );
    pictures.output.unwrap_or_else(|| {
        Err(format!(
            "Cannot extract image {index} on page {number} ({} images)",
            pictures.list.len()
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
        let bytes = std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
        let doc = super::parse(path, &bytes)?;
        let pdf = Pdf::new(bytes).map_err(|e| e.to_string())?;
        let ids = doc.page_iter().collect::<Vec<_>>();
        if ids.len() != pdf.pages().len() {
            return Err("Inconsistent PDF page tree".into());
        }
        Ok(Self { doc, pdf, ids })
    }

    pub fn visit(
        &self,
        numbers: Option<&[u32]>,
        text: bool,
        mut visit: impl FnMut(u32, lopdf::ObjectId, Vec<Value>, ExtractedPage) -> Result<(), String>,
    ) -> Result<(), String> {
        let cache = InterpreterCache::new();
        let mut process = |number: u32, id| {
            let page = page(&self.pdf, number)?;
            let result = content(
                page,
                &cache,
                PageContent {
                    layout: text.then(PdfPage::default),
                    ..Default::default()
                },
            );
            let layout = result
                .layout
                .map(|layout| layout.finish(&self.doc, id, page.media_box().y1))
                .unwrap_or_default();
            visit(number, id, result.list, layout)
        };
        if let Some(numbers) = numbers {
            for (&number, id) in numbers.iter().zip(super::select(&self.ids, numbers)?) {
                process(number, id)?;
            }
        } else {
            for (index, &id) in self.ids.iter().enumerate() {
                process(index as u32 + 1, id)?;
            }
        }
        Ok(())
    }
}
