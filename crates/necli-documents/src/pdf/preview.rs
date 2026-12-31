use super::{
    pages::Geometry,
    render::{Reader, Warnings},
};
use hayro::{
    kurbo::{Affine, Rect},
    vello_cpu::{self, color::palette::css::WHITE, Pixmap, RenderContext},
    RenderCache,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    path::Path,
    process::{Command, Stdio},
    time::Duration,
};
use wait_timeout::ChildExt;

#[derive(Clone, Copy, Deserialize)]
pub struct Region {
    pub x: f32,
    pub y: f32,
    pub width: f32,
    pub height: f32,
}

impl Region {
    pub(super) fn rect(self, geom: Geometry) -> Result<Rect, String> {
        let rect = Rect::new(
            self.x.into(),
            self.y.into(),
            (self.x + self.width).into(),
            (self.y + self.height).into(),
        );
        if !geom.viewport().contains_rect(rect) {
            return Err("Region outside the visible page".into());
        }
        Ok(rect)
    }
}

pub(super) fn bounds(r: Rect) -> [f32; 4] {
    [r.x0 as f32, r.y0 as f32, r.x1 as f32, r.y1 as f32]
}

fn dimensions(w: u32, h: u32) -> Result<(), String> {
    if !(1..=16384).contains(&h) || !(1..=16384).contains(&w) || w * h > 32_000_000 {
        Err("Preview exceeds the supported dimensions, choose a smaller width".into())
    } else {
        Ok(())
    }
}

pub(super) struct OcrWord {
    pub text: String,
    pub rect: Rect,
    pub confidence: f32,
    pub line: String,
}

impl Reader {
    pub(super) fn raster<'a>(
        &'a self,
        cache: &RenderCache<'a>,
        number: u32,
        width: u32,
        region: Option<Region>,
        warnings: &Warnings,
    ) -> Result<Pixmap, String> {
        let page = self.page(number)?;
        let geom = Geometry::new(&self.doc, self.ids[number as usize - 1])?;
        let view = region
            .map(|r| r.rect(geom))
            .transpose()?
            .unwrap_or_else(|| geom.viewport());
        let height = (width as f64 * view.height() / view.width()).round() as u32;
        dimensions(width, height)?;
        let transform =
            Affine::scale_non_uniform(width as f64 / view.width(), height as f64 / view.height())
                * Affine::translate((-view.x0, -view.y0))
                * geom.to_pdf().inverse();
        let mut ctx = RenderContext::new(width as u16, height as u16);
        hayro::render_into(
            page,
            cache,
            &warnings.settings(),
            &Default::default(),
            &mut ctx,
            transform,
        );
        ctx.flush();
        let mut pixels = Pixmap::new(ctx.width(), ctx.height());
        ctx.render_with(
            &mut pixels,
            &mut vello_cpu::Resources::default(),
            vello_cpu::RasterizerSettings {
                target_init: vello_cpu::TargetInit::Clear(WHITE),
                ..Default::default()
            },
        );
        Ok(pixels)
    }

    pub(super) fn ocr(
        &self,
        number: u32,
        lang: &str,
        warnings: &Warnings,
    ) -> Result<Vec<OcrWord>, String> {
        let geom = Geometry::new(&self.doc, self.ids[number as usize - 1])?;
        let pixels = self.raster(&RenderCache::new(), number, 2000, None, warnings)?;
        let scale_x = geom.width / f32::from(pixels.width());
        let scale_y = geom.height / f32::from(pixels.height());
        let tmp = tempfile::tempdir().map_err(|e| e.to_string())?;
        let input = tmp.path().join("page.png");
        let base = tmp.path().join("result");
        std::fs::write(&input, pixels.into_png().map_err(|e| e.to_string())?)
            .map_err(|e| e.to_string())?;
        let mut child = Command::new("tesseract")
            .arg(&input)
            .arg(&base)
            .args(["-l", lang, "tsv"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|e| format!("Cannot run Tesseract: {e}"))?;
        match child.wait_timeout(Duration::from_secs(60)) {
            Ok(Some(s)) if s.success() => {}
            Ok(Some(s)) => {
                return Err(format!(
                    "Tesseract failed ({s}), check language data for {lang}"
                ))
            }
            result => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(result
                    .err()
                    .map(|e| e.to_string())
                    .unwrap_or_else(|| "OCR timed out".into()));
            }
        }
        let data =
            std::fs::read_to_string(base.with_extension("tsv")).map_err(|e| e.to_string())?;
        let mut words = Vec::new();
        for row in data.lines().skip(1) {
            let f: Vec<_> = row.splitn(12, '\t').collect();
            if f.len() != 12 || f[0] != "5" || f[11].trim().is_empty() {
                continue;
            }
            let n = |i: usize| f[i].parse::<f32>().map_err(|e| e.to_string());
            let (x, y) = (n(6)? * scale_x, n(7)? * scale_y);
            words.push(OcrWord {
                text: f[11].to_owned(),
                rect: Rect::new(
                    x.into(),
                    y.into(),
                    (x + n(8)? * scale_x).into(),
                    (y + n(9)? * scale_y).into(),
                ),
                confidence: n(10)?,
                line: f[2..5].join("."),
            });
        }
        Ok(words)
    }
}

pub fn render(
    path: &Path,
    numbers: &[u32],
    width: u32,
    columns: u32,
    region: Option<Region>,
) -> Result<(Vec<u8>, Value), String> {
    let reader = Reader::open(path)?;
    let ids = super::select(&reader.ids, numbers)?;
    let cols = columns.min(ids.len() as u32);
    let mut heights = Vec::new();
    for row in ids.chunks(cols as usize) {
        let mut h = 0;
        for &id in row {
            let geom = Geometry::new(&reader.doc, id)?;
            let view = region
                .map(|r| r.rect(geom))
                .transpose()?
                .unwrap_or_else(|| geom.viewport());
            h = h.max((width as f64 * view.height() / view.width()).round() as u32);
        }
        dimensions(width, h)?;
        heights.push(h);
    }
    let (w, h) = (width * cols, heights.iter().sum::<u32>());
    dimensions(w, h)?;
    let cache = RenderCache::new();
    let mut sheet = Pixmap::new(w as u16, h as u16);
    sheet.data_as_u8_slice_mut().fill(255);
    let mut top = 0;
    let mut issues = Vec::new();
    let mut tiles = Vec::new();
    for (row, &height) in numbers.chunks(cols as usize).zip(&heights) {
        for (col, &number) in row.iter().enumerate() {
            let warnings = Warnings::default();
            let pixels = reader.raster(&cache, number, width, region, &warnings)?;
            let left = col as u32 * width;
            tiles.push(
                json!({"page":number,"x":left,"y":top,"width":width,"height":pixels.height()}),
            );
            for (i, line) in pixels
                .data_as_u8_slice()
                .chunks_exact(width as usize * 4)
                .enumerate()
            {
                let offset = ((top as usize + i) * w as usize + left as usize) * 4;
                sheet.data_as_u8_slice_mut()[offset..offset + line.len()].copy_from_slice(line);
            }
            for issue in warnings.take() {
                issues.push(format!("Page {number}: {issue}"));
            }
        }
        top += height;
    }
    Ok((
        sheet.into_png().map_err(|e| e.to_string())?,
        json!({"tiles":tiles,"warnings":issues,"width":w,"height":h}),
    ))
}
