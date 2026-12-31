use super::{
    flow,
    graphics::{vector, Images},
    typeset::{self, num, Fonts, Line, Link},
};
use hayro::kurbo::{Affine, Rect as Box2};
use krilla::{
    action::LinkAction,
    annotation::{Annotation, LinkAnnotation, Target},
    color::rgb,
    destination::{Destination, XyzDestination},
    geom::{PathBuilder, Point, Rect, Transform},
    num::NormalizedF32,
    page::PageSettings,
    paint::{Fill, FillRule},
    surface::Surface,
    tagging::{ContentTag, ListNumbering, TableHeaderScope, Tag, TagGroup, TagTree},
    Document, SerializeSettings,
};
use serde_json::{json, Value};
use std::{
    io::Read,
    num::{NonZeroU16, NonZeroU32},
    path::Path,
};

pub(super) fn asset(path: &Path) -> Result<Vec<u8>, String> {
    let mut buf = Vec::new();
    std::fs::File::open(path)
        .map_err(|e| format!("{}: {e}", path.display()))?
        .take(64 * 1024 * 1024 + 1)
        .read_to_end(&mut buf)
        .map_err(|e| e.to_string())?;
    if buf.len() > 64 * 1024 * 1024 {
        return Err(format!("Asset exceeds 64 MiB: {}", path.display()));
    }
    Ok(buf)
}
pub(super) fn rgb(color: Option<&str>) -> Result<rgb::Color, String> {
    let hex = color.unwrap_or("000000").trim_start_matches('#');
    let [_, r, g, b] = u32::from_str_radix(hex, 16)
        .map_err(|e| e.to_string())?
        .to_be_bytes();
    Ok(rgb::Color::new(r, g, b))
}
pub(super) fn paint(color: Option<&str>, alpha: Option<f32>) -> Result<Fill, String> {
    Ok(Fill {
        paint: rgb(color)?.into(),
        opacity: NormalizedF32::new(alpha.unwrap_or(1.)).ok_or("Invalid opacity")?,
        ..Default::default()
    })
}
pub(super) fn rectangle(x: f32, y: f32, w: f32, h: f32) -> Result<krilla::geom::Path, String> {
    let mut path = PathBuilder::new();
    path.push_rect(Rect::from_xywh(x, y, w, h).ok_or("Invalid rectangle")?);
    path.finish().ok_or_else(|| "Empty rectangle".into())
}

#[derive(Clone, Default)]
pub(super) struct Item {
    pub spec: Value,
    pub lines: Vec<Line>,
    pub children: Vec<Item>,
}
impl Item {
    pub fn raw(spec: Value) -> Self {
        Self {
            spec,
            ..Default::default()
        }
    }
    pub fn group(role: &str, children: Vec<Self>) -> Self {
        Self {
            spec: json!({"type":"group","role":role}),
            children,
            ..Default::default()
        }
    }
    pub fn text(spec: Value, lines: Vec<Line>) -> Self {
        Self {
            spec,
            lines,
            ..Default::default()
        }
    }
}
pub(super) struct Page {
    pub width: f32,
    pub height: f32,
    pub items: Vec<Item>,
    pub number: usize,
}
impl Page {
    pub fn sheet(spec: &Value, number: usize) -> Self {
        let (w, h) = match spec["size"].as_str() {
            Some("Letter") => (612., 792.),
            Some("Legal") => (612., 1008.),
            Some("A3") => (842., 1191.),
            Some("A5") => (420., 595.),
            _ => (595., 842.),
        };
        let (mut width, mut height) = (num(spec, "width", w), num(spec, "height", h));
        if spec["orientation"] == "landscape" && width < height
            || spec["orientation"] == "portrait" && width > height
        {
            std::mem::swap(&mut width, &mut height)
        }
        Self {
            width,
            height,
            number,
            items: spec["items"]
                .as_array()
                .into_iter()
                .flatten()
                .cloned()
                .map(Item::raw)
                .collect(),
        }
    }
}

struct Canvas<'a> {
    fonts: &'a mut Fonts,
    images: &'a mut Images,
    view: Box2,
    number: usize,
    total: usize,
    tagged: bool,
    links: Vec<Link>,
    boxes: Vec<Box2>,
    issues: Vec<String>,
}

fn tag(v: &Value) -> TagGroup {
    let alt = v["alt"].as_str().map(str::to_owned);
    let rows = NonZeroU32::new(num(v, "rowSpan", 1.) as u32);
    let cols = NonZeroU32::new(num(v, "colSpan", 1.) as u32);
    match v["role"].as_str().or(v["type"].as_str()) {
        Some("heading") => TagGroup::new(Tag::Hn(
            NonZeroU16::new(num(v, "level", 1.) as u16).unwrap_or(NonZeroU16::MIN),
            v["text"].as_str().map(str::to_owned),
        )),
        Some("table") => TagGroup::new(Tag::Table),
        Some("row") => TagGroup::new(Tag::TR),
        Some("headerCell") => TagGroup::new(
            Tag::TH(TableHeaderScope::Column)
                .with_row_span(rows)
                .with_col_span(cols),
        ),
        Some("cell") => TagGroup::new(Tag::TD.with_row_span(rows).with_col_span(cols)),
        Some("image" | "chart") => TagGroup::new(Tag::Figure(alt)),
        Some("formula") => TagGroup::new(Tag::Formula(alt)),
        Some("list") => TagGroup::new(Tag::L(if v["ordered"] == true {
            ListNumbering::Decimal
        } else {
            ListNumbering::Disc
        })),
        Some("listItem") => TagGroup::new(Tag::LI),
        Some("listBody") => TagGroup::new(Tag::LBody),
        Some("text" | "paragraph") => TagGroup::new(Tag::P),
        _ => TagGroup::new(Tag::Div),
    }
}

fn transform(t: Affine) -> Transform {
    let [a, b, c, d, e, f] = t.as_coeffs().map(|n| n as f32);
    Transform::from_row(a, b, c, d, e, f)
}
impl Canvas<'_> {
    fn text(&mut self, s: &mut Surface<'_>, item: &Item, t: Affine) -> Result<(), String> {
        let v = &item.spec;
        let x = num(v, "x", 0.);
        let y = num(v, "y", 0.);
        let width = num(v, "width", self.view.width() as f32 - x);
        let measured;
        let lines = if item.lines.is_empty() {
            measured = typeset::layout(self.fonts, v, width, self.number, self.total)?;
            &measured
        } else {
            &item.lines
        };
        let natural = typeset::height(lines);
        let height = num(v, "height", natural);
        let mut top = if v["height"].is_number() || v["top"] == true {
            y
        } else {
            y - lines[0].ascent
        };
        let clip = v["overflow"] == "clip";
        if clip {
            s.push_clip_path(&rectangle(x, top, width, height)?, &FillRule::NonZero);
        }
        top += match v["valign"].as_str() {
            Some("middle") => (height - natural) * 0.5,
            Some("bottom") => height - natural,
            _ => 0.,
        }
        .max(0.);
        let mut issue = None;
        let mut rect = None::<Box2>;
        let mut result = Ok(());
        for (i, line) in lines.iter().enumerate() {
            let left = x + line.offset;
            let bbox = t.transform_rect_bbox(Box2::new(
                left.into(),
                top.into(),
                (left + line.width).into(),
                (top + line.height()).into(),
            ));
            if natural > height + 0.01
                || line.offset + line.width > width + 0.01
                || !self.view.inflate(0.01, 0.01).contains_rect(bbox)
            {
                issue.get_or_insert_with(||format!("Page {}: text at ({x}, {y}), line {} exceeds its box or page (measured {natural:.2} pt high, available {height:.2} pt)",self.number,i+1));
            }
            rect = Some(rect.map_or(bbox, |r| r.union(bbox)));
            let mut links = Vec::new();
            result = line.draw(s, x, top + line.ascent, &mut links);
            if result.is_err() {
                break;
            }
            for mut link in links {
                link.rect = t.transform_rect_bbox(link.rect).intersect(self.view);
                if link.rect.area() > 0. {
                    self.links.push(link)
                }
            }
            top += line.advance;
        }
        if clip {
            s.pop()
        }
        result?;
        if let Some(issue) = issue {
            if clip || v["overflow"] == "warn" {
                self.issues.push(issue)
            } else {
                return Err(issue);
            }
        }
        if let Some(r) = rect {
            if self
                .boxes
                .iter()
                .rev()
                .take(128)
                .any(|b| r.intersect(*b).area() > 0.15 * r.area().min(b.area()))
                && self.issues.len() < 100
            {
                self.issues.push(format!(
                    "Page {}: overlapping text at ({x}, {y})",
                    self.number
                ));
            }
            self.boxes.push(r);
        }
        Ok(())
    }
    fn item(
        &mut self,
        s: &mut Surface<'_>,
        item: &Item,
        parent: Affine,
    ) -> Result<TagGroup, String> {
        let v = &item.spec;
        let x = num(v, "x", 0.);
        let y = num(v, "y", 0.);
        let kind = v["type"].as_str().unwrap_or_default();
        let group = kind == "group";
        let mut node = tag(v);
        let rotation = Affine::rotate_about(
            f64::from(num(v, "angle", 0.)).to_radians(),
            (x as f64, y as f64),
        );
        let local = if group {
            rotation
                * Affine::translate((x as f64, y as f64))
                * Affine::scale_non_uniform(
                    num(v, "scaleX", 1.) as f64,
                    num(v, "scaleY", 1.) as f64,
                )
        } else {
            rotation
        };
        let t = parent * local;
        if t.as_coeffs()
            .iter()
            .any(|c| !c.is_finite() || c.abs() > 1e8)
        {
            return Err("Drawing transform exceeds supported range".into());
        }
        let clip = v
            .get("clip")
            .map(|c| {
                rectangle(
                    num(c, "x", 0.),
                    num(c, "y", 0.),
                    num(c, "width", 0.),
                    num(c, "height", 0.),
                )
            })
            .transpose()?;
        if local != Affine::IDENTITY {
            s.push_transform(&transform(local))
        }
        let opacity = matches!(kind, "image" | "group") && v["opacity"].is_number();
        if opacity {
            s.push_opacity(NormalizedF32::new(num(v, "opacity", 1.)).unwrap());
        }
        if let Some(c) = &clip {
            s.push_clip_path(c, &FillRule::NonZero);
        }
        let result = if group {
            let mut visit = |child: &Item| -> Result<(), String> {
                let sub = self.item(s, child, t)?;
                if self.tagged {
                    node.push(sub)
                }
                Ok(())
            };
            if let Some(children) = v["items"].as_array() {
                children
                    .iter()
                    .try_for_each(|v| visit(&Item::raw(v.clone())))
            } else {
                item.children.iter().try_for_each(visit)
            }
        } else {
            if self.tagged {
                node.push(s.start_tagged(ContentTag::Other));
            }
            let result = match kind {
                "text" => self.text(s, item, t),
                "image" => self.images.draw(s, v),
                _ => vector(s, v),
            };
            if self.tagged {
                s.end_tagged();
            }
            result
        };
        if clip.is_some() {
            s.pop()
        }
        if opacity {
            s.pop()
        }
        if local != Affine::IDENTITY {
            s.pop()
        }
        result?;
        Ok(node)
    }
}

pub(super) fn render(
    pages: &[Page],
    total: usize,
    fonts: &mut Fonts,
    tagged: bool,
    language: Option<&str>,
    headings: &[flow::Heading],
) -> Result<(Vec<u8>, Vec<String>), String> {
    let mut doc = Document::new_with(SerializeSettings {
        xmp_metadata: false,
        enable_tagging: tagged,
        ..Default::default()
    });
    if let Some(lang) = language {
        doc.set_metadata(krilla::metadata::Metadata::new().language(lang.to_owned()));
    }
    let mut tree = TagTree::new();
    let mut images = Images::default();
    let mut issues = Vec::new();
    for spec in pages {
        let mut page = doc.start_page_with(
            PageSettings::from_wh(spec.width, spec.height).ok_or("Invalid page dimensions")?,
        );
        let mut canvas = Canvas {
            fonts,
            images: &mut images,
            number: spec.number,
            total,
            tagged,
            view: Box2::new(0., 0., spec.width.into(), spec.height.into()),
            links: vec![],
            boxes: vec![],
            issues: vec![],
        };
        {
            let mut surface = page.surface();
            for (i, item) in spec.items.iter().enumerate() {
                let group = canvas
                    .item(&mut surface, item, Affine::IDENTITY)
                    .map_err(|e| format!("Page {}, item {}: {e}", spec.number, i + 1))?;
                if tagged {
                    tree.push(group)
                }
            }
        }
        for link in canvas.links {
            let target = if let Some(n) = link.page {
                if n == 0 || n > pages.len() {
                    return Err(format!("Link target page {n} outside document"));
                }
                Target::Destination(Destination::Xyz(XyzDestination::new(
                    n - 1,
                    Point::from_xy(0., 0.),
                )))
            } else {
                Target::Action(LinkAction::new(link.uri.clone().unwrap_or_default()).into())
            };
            let [l, t, r, b] = super::preview::bounds(link.rect);
            let annotation = Annotation::new_link(
                LinkAnnotation::new(
                    Rect::from_ltrb(l, t, r, b).ok_or("Empty link rectangle")?,
                    target,
                ),
                link.uri,
            );
            if tagged {
                let mut group = TagGroup::new(Tag::Link);
                group.push(page.add_tagged_annotation(annotation));
                tree.push(group)
            } else {
                page.add_annotation(annotation)
            }
        }
        issues.extend(canvas.issues);
    }
    if tagged {
        doc.set_tag_tree(tree)
    }
    if !headings.is_empty() {
        doc.set_outline(flow::outline(headings))
    }
    issues.append(&mut fonts.warnings);
    Ok((doc.finish().map_err(|e| e.to_string())?, issues))
}

pub(super) fn compose<'a>(
    pages: impl IntoIterator<Item = (usize, f32, f32, &'a [Value])>,
    total: usize,
    warnings: &mut Vec<String>,
) -> Result<lopdf::Document, String> {
    let specs = pages
        .into_iter()
        .map(|(number, width, height, items)| Page {
            number,
            width,
            height,
            items: items.iter().cloned().map(Item::raw).collect(),
        })
        .collect::<Vec<_>>();
    let (data, issues) = render(&specs, total, &mut Fonts::default(), false, None, &[])?;
    warnings.extend(issues);
    lopdf::Document::load_mem(&data).map_err(|e| e.to_string())
}

pub fn document(recipe: &Value) -> Result<(Vec<u8>, Value), String> {
    let mut fonts = Fonts::default();
    let (pages, headings) = if let Some(blocks) = recipe["blocks"].as_array() {
        flow::paginate(&mut fonts, recipe, blocks)?
    } else {
        let pages = if let Some(sheets) = recipe["sheets"].as_array() {
            sheets
                .iter()
                .enumerate()
                .map(|(i, s)| Page::sheet(s, i + 1))
                .collect()
        } else {
            vec![Page::sheet(&Value::Null, 1)]
        };
        (pages, vec![])
    };
    let (mut data, warnings) = render(
        &pages,
        pages.len(),
        &mut fonts,
        recipe["tagged"]
            .as_bool()
            .unwrap_or(recipe["blocks"].is_array()),
        recipe["language"].as_str(),
        &headings,
    )?;
    if recipe["metadata"].is_object() {
        data = super::pages::save(
            lopdf::Document::load_mem(&data).map_err(|e| e.to_string())?,
            recipe.get("metadata"),
        )?;
    }
    Ok((data, json!({"pageCount":pages.len(),"warnings":warnings})))
}
