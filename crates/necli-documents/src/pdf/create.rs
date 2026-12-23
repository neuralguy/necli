use crate::FONTS;
use krilla::{
    color::rgb,
    geom::{PathBuilder, Point, Rect, Size, Transform},
    image::Image,
    num::NormalizedF32,
    page::PageSettings,
    paint::{Fill, Stroke},
    surface::Surface,
    text::{Font, TextDirection},
    Document, SerializeSettings,
};
use resvg::usvg::fontdb::{Family, Query, Weight, ID};
use serde::Deserialize;
use std::{collections::HashMap, path::PathBuf};

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Item {
    Text {
        x: f32,
        y: f32,
        text: String,
        size: Option<f32>,
        font: Option<String>,
        #[serde(default)]
        bold: bool,
        color: Option<String>,
        opacity: Option<f32>,
        angle: Option<f32>,
        width: Option<f32>,
    },
    Rect {
        x: f32,
        y: f32,
        width: f32,
        height: f32,
        color: Option<String>,
        opacity: Option<f32>,
    },
    Line {
        x: f32,
        y: f32,
        x2: f32,
        y2: f32,
        thickness: Option<f32>,
        color: Option<String>,
    },
    Image {
        path: PathBuf,
        x: f32,
        y: f32,
        width: f32,
        height: f32,
    },
}

#[derive(Deserialize, Default)]
pub struct Page {
    pub width: Option<f32>,
    pub height: Option<f32>,
    #[serde(default)]
    pub items: Vec<Item>,
}

struct Typeface {
    data: krilla::Data,
    index: u32,
    font: Font,
}

#[derive(Default)]
struct Assets {
    fonts: HashMap<ID, Typeface>,
    pictures: HashMap<PathBuf, Image>,
}

impl Assets {
    fn font(&mut self, name: Option<&str>, bold: bool) -> Result<&Typeface, String> {
        let family = name.map(Family::Name).unwrap_or(Family::SansSerif);
        let id = FONTS
            .query(&Query {
                families: &[family],
                weight: if bold { Weight::BOLD } else { Weight::NORMAL },
                ..Default::default()
            })
            .ok_or_else(|| format!("Font not available: {}", name.unwrap_or("sans-serif")))?;
        let slot = self.fonts.entry(id);
        Ok(match slot {
            std::collections::hash_map::Entry::Occupied(e) => e.into_mut(),
            std::collections::hash_map::Entry::Vacant(e) => {
                let (data, index) = FONTS
                    .with_face_data(id, |bytes, index| {
                        (krilla::Data::from(bytes.to_vec()), index)
                    })
                    .ok_or("Cannot read font")?;
                let font = Font::new(data.clone(), index).ok_or("Cannot embed font")?;
                e.insert(Typeface { data, index, font })
            }
        })
    }
}

fn paint(color: &Option<String>, opacity: Option<f32>) -> Result<Fill, String> {
    let hex = color.as_deref().unwrap_or("000000").trim_start_matches('#');
    let rgb = u32::from_str_radix(hex, 16)
        .map_err(|e| e.to_string())?
        .to_be_bytes();
    Ok(Fill {
        paint: rgb::Color::new(rgb[1], rgb[2], rgb[3]).into(),
        opacity: NormalizedF32::new(opacity.unwrap_or(1.0)).ok_or("Invalid opacity")?,
        ..Default::default()
    })
}

fn lines<'a>(
    face: &Typeface,
    text: &'a str,
    size: f32,
    width: Option<f32>,
) -> Result<Vec<&'a str>, String> {
    let font =
        rustybuzz::Face::from_slice(face.data.as_ref(), face.index).ok_or("Cannot measure font")?;
    let mut lines = Vec::new();
    for paragraph in text.split('\n') {
        let mut start = 0;
        let mut length = 0.0;
        let mut offset = 0;
        for word in paragraph.split_inclusive(char::is_whitespace) {
            let mut buffer = rustybuzz::UnicodeBuffer::new();
            buffer.push_str(word);
            let shaped = rustybuzz::shape(&font, &[], buffer);
            if shaped.glyph_infos().iter().any(|g| g.glyph_id == 0) {
                return Err(format!(
                    "Font lacks glyphs for {word:?}, choose another font"
                ));
            }
            let advance = shaped
                .glyph_positions()
                .iter()
                .map(|g| g.x_advance as f32)
                .sum::<f32>()
                * size
                / face.font.units_per_em();
            if offset > start && width.is_some_and(|limit| length + advance > limit) {
                lines.push(paragraph[start..offset].trim_end());
                start = offset;
                length = 0.0;
            }
            length += advance;
            offset += word.len();
        }
        lines.push(&paragraph[start..]);
    }
    Ok(lines)
}

fn draw(
    surface: &mut Surface<'_>,
    assets: &mut Assets,
    item: &Item,
    number: usize,
    total: usize,
) -> Result<(), String> {
    surface.set_stroke(None);
    match item {
        Item::Text {
            x,
            y,
            text,
            size,
            font,
            bold,
            color,
            opacity,
            angle,
            width,
        } => {
            let face = assets.font(font.as_deref(), *bold)?;
            let size = size.unwrap_or(12.0);
            let text = text
                .replace("{page}", &number.to_string())
                .replace("{pages}", &total.to_string());
            let lines = lines(face, &text, size, *width)?;
            surface.set_fill(Some(paint(color, *opacity)?));
            if let Some(angle) = angle {
                surface.push_transform(&Transform::from_rotate_at(*angle, *x, *y));
            }
            for (i, line) in lines.into_iter().enumerate() {
                let at = Point::from_xy(*x, *y + i as f32 * size * 1.25);
                surface.draw_text(
                    at,
                    face.font.clone(),
                    size,
                    line,
                    false,
                    TextDirection::Auto,
                );
            }
            if angle.is_some() {
                surface.pop();
            }
        }
        Item::Rect {
            x,
            y,
            width,
            height,
            color,
            opacity,
        } => {
            surface.set_fill(Some(paint(color, *opacity)?));
            let mut path = PathBuilder::new();
            path.push_rect(Rect::from_xywh(*x, *y, *width, *height).ok_or("Invalid rectangle")?);
            surface.draw_path(&path.finish().ok_or("Empty rectangle")?);
        }
        Item::Line {
            x,
            y,
            x2,
            y2,
            thickness,
            color,
        } => {
            surface.set_fill(None);
            surface.set_stroke(Some(Stroke {
                paint: paint(color, None)?.paint,
                width: thickness.unwrap_or(1.0),
                ..Default::default()
            }));
            let mut path = PathBuilder::new();
            path.move_to(*x, *y);
            path.line_to(*x2, *y2);
            surface.draw_path(&path.finish().ok_or("Empty line")?);
        }
        Item::Image {
            path,
            x,
            y,
            width,
            height,
        } => {
            let picture = match assets.pictures.entry(path.clone()) {
                std::collections::hash_map::Entry::Occupied(e) => e.into_mut(),
                std::collections::hash_map::Entry::Vacant(e) => {
                    let bytes =
                        std::fs::read(path).map_err(|e| format!("{}: {e}", path.display()))?;
                    let picture = match image::guess_format(&bytes).map_err(|e| e.to_string())? {
                        image::ImageFormat::Png => Image::from_png(bytes.into(), true),
                        image::ImageFormat::Jpeg => Image::from_jpeg(bytes.into(), true),
                        image::ImageFormat::WebP => Image::from_webp(bytes.into(), true),
                        image::ImageFormat::Gif => Image::from_gif(bytes.into(), true),
                        _ => return Err("Expected a PNG, JPEG, GIF or WebP image".into()),
                    }?;
                    e.insert(picture)
                }
            };
            let size = Size::from_wh(*width, *height).ok_or("Invalid image dimensions")?;
            surface.push_transform(&Transform::from_translate(*x, *y));
            surface.draw_image(picture.clone(), size);
            surface.pop();
        }
    }
    Ok(())
}

pub(super) fn compose<'a>(
    pages: impl IntoIterator<Item = (usize, f32, f32, &'a [Item])>,
    total: usize,
) -> Result<lopdf::Document, String> {
    let mut assets = Assets::default();
    let mut doc = Document::new_with(SerializeSettings {
        xmp_metadata: false,
        ..Default::default()
    });
    for (number, width, height, items) in pages {
        let settings = PageSettings::from_wh(width, height).ok_or("Invalid page dimensions")?;
        let mut page = doc.start_page_with(settings);
        let mut surface = page.surface();
        for item in items {
            draw(&mut surface, &mut assets, item, number, total)?;
        }
    }
    let bytes = doc.finish().map_err(|e| e.to_string())?;
    lopdf::Document::load_mem(&bytes).map_err(|e| e.to_string())
}

pub fn document(pages: &[Page]) -> Result<lopdf::Document, String> {
    let specs = pages.iter().enumerate().map(|(i, page)| {
        (
            i + 1,
            page.width.unwrap_or(595.0),
            page.height.unwrap_or(842.0),
            page.items.as_slice(),
        )
    });
    compose(specs, pages.len())
}
