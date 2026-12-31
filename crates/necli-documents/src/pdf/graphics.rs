use super::{
    create::{asset, paint, rectangle},
    typeset::num,
};
use krilla::{
    geom::{Path, PathBuilder, Size, Transform},
    image::Image,
    num::NormalizedF32,
    paint::{FillRule, LinearGradient, Stop, Stroke, StrokeDash},
    surface::Surface,
};
use serde_json::Value;
use std::{collections::HashMap, path::PathBuf};

fn path_data(d: &str, x: f32, y: f32) -> Result<Path, String> {
    use svgtypes::SimplePathSegment::*;
    let mut path = PathBuilder::new();
    for seg in svgtypes::SimplifyingPathParser::from(d) {
        let point = |u: f64, v: f64| -> Result<(f32, f32), String> {
            if u.abs() > 1e6 || v.abs() > 1e6 {
                return Err("Vector coordinate outside drawing range".into());
            }
            Ok((x + u as f32, y + v as f32))
        };
        match seg.map_err(|e| e.to_string())? {
            MoveTo { x, y } => {
                let (a, b) = point(x, y)?;
                path.move_to(a, b)
            }
            LineTo { x, y } => {
                let (a, b) = point(x, y)?;
                path.line_to(a, b)
            }
            CurveTo {
                x1,
                y1,
                x2,
                y2,
                x,
                y,
            } => {
                let (a, b) = point(x1, y1)?;
                let (c, d) = point(x2, y2)?;
                let (e, f) = point(x, y)?;
                path.cubic_to(a, b, c, d, e, f)
            }
            Quadratic { x1, y1, x, y } => {
                let (a, b) = point(x1, y1)?;
                let (c, d) = point(x, y)?;
                path.quad_to(a, b, c, d)
            }
            ClosePath => path.close(),
        }
    }
    path.finish().ok_or_else(|| "Empty vector path".into())
}

pub(super) fn vector(s: &mut Surface<'_>, v: &Value) -> Result<(), String> {
    let x = num(v, "x", 0.);
    let y = num(v, "y", 0.);
    let w = num(v, "width", 0.);
    let h = num(v, "height", 0.);
    let kind = v["type"].as_str().unwrap_or_default();
    let path = match kind {
        "line" => {
            let mut p = PathBuilder::new();
            p.move_to(x, y);
            p.line_to(num(v, "x2", 0.), num(v, "y2", 0.));
            p.finish().ok_or("Empty line")?
        }
        "path" => path_data(v["d"].as_str().unwrap_or_default(), x, y)?,
        "polygon" => {
            let mut p = PathBuilder::new();
            for (i, point) in v["points"].as_array().unwrap().iter().enumerate() {
                let a = x + point[0].as_f64().unwrap() as f32;
                let b = y + point[1].as_f64().unwrap() as f32;
                if i == 0 {
                    p.move_to(a, b)
                } else {
                    p.line_to(a, b)
                }
            }
            p.close();
            p.finish().ok_or("Empty polygon")?
        }
        "ellipse" | "circle" => {
            let a = w * 0.5;
            let b = h * 0.5;
            path_data(
                &format!("M0 {b} A{a} {b} 0 1 1 {w} {b} A{a} {b} 0 1 1 0 {b} Z"),
                x,
                y,
            )?
        }
        "rect" if num(v, "radius", 0.) > 0. => {
            let r = num(v, "radius", 0.).min(w.min(h) * 0.5);
            let right = w - r;
            let bottom = h - r;
            path_data(&format!("M{r} 0 H{right} Q{w} 0 {w} {r} V{bottom} Q{w} {h} {right} {h} H{r} Q0 {h} 0 {bottom} V{r} Q0 0 {r} 0 Z"),x,y)?
        }
        "rect" => rectangle(x, y, w, h)?,
        _ => return Err(format!("Unsupported graphic {kind}")),
    };
    let alpha = num(v, "opacity", 1.);
    let mut fill = paint(v["color"].as_str(), Some(alpha))?;
    if let Some(colors) = v["gradient"].as_array() {
        let mut stops = Vec::new();
        for (i, c) in colors.iter().enumerate() {
            stops.push(Stop {
                offset: NormalizedF32::new(i as f32 / (colors.len() - 1) as f32).unwrap(),
                color: super::create::rgb(c.as_str())?.into(),
                opacity: NormalizedF32::new(1.).unwrap(),
            })
        }
        fill.paint = LinearGradient {
            x1: x,
            y1: y,
            x2: x + w.max(1.),
            y2: y,
            stops,
            anti_alias: true,
            spread_method: Default::default(),
            transform: Transform::identity(),
        }
        .into();
    }
    let stroke = if kind == "line" || v["stroke"].is_string() {
        let color = if kind == "line" {
            v["color"].as_str()
        } else {
            v["stroke"].as_str()
        };
        Some(Stroke {
            paint: paint(color, None)?.paint,
            width: num(v, "thickness", 1.),
            opacity: fill.opacity,
            dash: v["dash"].as_array().map(|a| StrokeDash {
                array: a.iter().map(|n| n.as_f64().unwrap() as f32).collect(),
                offset: 0.,
            }),
            ..Default::default()
        })
    } else {
        None
    };
    s.set_fill((kind != "line" && v["fill"] != false).then_some(fill));
    s.set_stroke(stroke);
    s.draw_path(&path);
    Ok(())
}

#[derive(Default)]
pub(super) struct Images {
    pictures: HashMap<(PathBuf, String), Image>,
}
impl Images {
    fn load(&mut self, v: &Value) -> Result<Image, String> {
        let path = PathBuf::from(v["path"].as_str().ok_or("Missing image path")?);
        let key = (
            path.clone(),
            format!("{}:{}:{}", v["crop"], v["maxPixels"], v["quality"]),
        );
        if let Some(pic) = self.pictures.get(&key) {
            return Ok(pic.clone());
        }
        let data = asset(&path)?;
        let max = v["maxPixels"].as_f64().unwrap_or(32_000_000.) as u64;
        let picture = if path
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("svg"))
        {
            let mut opts = resvg::usvg::Options {
                fontdb: crate::FONTS.clone(),
                ..Default::default()
            };
            opts.image_href_resolver.resolve_string = Box::new(|_, _| None);
            let tree = resvg::usvg::Tree::from_data(&data, &opts).map_err(|e| e.to_string())?;
            let size = tree.size();
            let scale = (max as f32 / (size.width() * size.height())).sqrt().min(2.);
            let w = (size.width() * scale).ceil() as u32;
            let h = (size.height() * scale).ceil() as u32;
            if u64::from(w) * u64::from(h) > 32_100_000 {
                return Err("SVG raster exceeds 32 megapixels".into());
            }
            let mut pix = resvg::tiny_skia::Pixmap::new(w, h).ok_or("Invalid SVG size")?;
            resvg::render(
                &tree,
                resvg::tiny_skia::Transform::from_scale(scale, scale),
                &mut pix.as_mut(),
            );
            Image::from_png(pix.encode_png().map_err(|e| e.to_string())?.into(), true)?
        } else {
            let dims = imagesize::blob_size(&data).map_err(|e| e.to_string())?;
            let count = dims.width.saturating_mul(dims.height) as u64;
            if count > 64_000_000 {
                return Err("Source image exceeds 64 megapixels".into());
            }
            if v["crop"].is_object() || v["quality"].is_number() || count > max {
                let mut pixels = image::load_from_memory(&data).map_err(|e| e.to_string())?;
                if let Some(crop) = v.get("crop") {
                    let n = |key: &str| crop[key].as_f64().unwrap() as u32;
                    let (x, y, w, h) = (n("x"), n("y"), n("width"), n("height"));
                    if x.saturating_add(w) > pixels.width() || y.saturating_add(h) > pixels.height()
                    {
                        return Err("Crop exceeds image bounds".into());
                    }
                    pixels = pixels.crop_imm(x, y, w, h);
                }
                let scale = (max as f64 / (pixels.width() as f64 * pixels.height() as f64)).sqrt();
                if scale < 1. {
                    pixels = pixels.resize(
                        (pixels.width() as f64 * scale).max(1.) as u32,
                        (pixels.height() as f64 * scale).max(1.) as u32,
                        image::imageops::FilterType::Lanczos3,
                    );
                }
                if let Some(quality) = v["quality"].as_f64() {
                    let mut data = Vec::new();
                    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut data, quality as u8)
                        .encode_image(&pixels.to_rgb8())
                        .map_err(|e| e.to_string())?;
                    Image::from_jpeg(data.into(), true)?
                } else {
                    let (w, h) = (pixels.width(), pixels.height());
                    Image::from_rgba8(pixels.into_rgba8().into_raw(), w, h)
                }
            } else {
                match image::guess_format(&data).map_err(|e| e.to_string())? {
                    image::ImageFormat::Png => Image::from_png(data.into(), true),
                    image::ImageFormat::Jpeg => Image::from_jpeg(data.into(), true),
                    image::ImageFormat::Gif => Image::from_gif(data.into(), true),
                    image::ImageFormat::WebP => Image::from_webp(data.into(), true),
                    _ => return Err("Expected PNG, JPEG, GIF, WebP or SVG".into()),
                }?
            }
        };
        self.pictures.insert(key, picture.clone());
        Ok(picture)
    }
    pub fn draw(&mut self, s: &mut Surface<'_>, v: &Value) -> Result<(), String> {
        let image = self.load(v)?;
        let (iw, ih) = image.size();
        let x = num(v, "x", 0.);
        let y = num(v, "y", 0.);
        let w = num(v, "width", 0.);
        let h = num(v, "height", 0.);
        let cover = v["fit"] == "cover";
        let (dw, dh) = if cover || v["fit"] == "contain" {
            let (a, b) = (w / iw as f32, h / ih as f32);
            let scale = if cover { a.max(b) } else { a.min(b) };
            (iw as f32 * scale, ih as f32 * scale)
        } else {
            (w, h)
        };
        let size = Size::from_wh(dw, dh).ok_or("Invalid image dimensions")?;
        if cover {
            s.push_clip_path(&rectangle(x, y, w, h)?, &FillRule::NonZero)
        }
        s.push_transform(&Transform::from_translate(
            x + (w - dw) * 0.5,
            y + (h - dh) * 0.5,
        ));
        s.draw_image(image, size);
        s.pop();
        if cover {
            s.pop()
        }
        Ok(())
    }
}
