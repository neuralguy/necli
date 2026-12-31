use super::{
    create::asset,
    navigation::{self, annotations, rect, Navigation},
    pages::{self, Geometry},
    preview::{bounds, Region},
    render::{Reader, Warnings},
    streams,
};
use hayro::{
    kurbo::{Affine, Rect},
    RenderCache,
};
use lopdf::{content::Content, dictionary, Document, Object, ObjectId, Stream};
use serde_json::Value;
use std::path::Path;

pub(super) fn array(r: Rect) -> Vec<Object> {
    bounds(r).map(Object::Real).into()
}

fn region(v: &Value, g: Geometry) -> Result<Rect, String> {
    serde_json::from_value::<Region>(v.clone())
        .map_err(|e| e.to_string())?
        .rect(g)
}

pub(super) fn geometry(doc: &mut Document, id: ObjectId, op: &Value) -> Result<(), String> {
    let g = Geometry::new(doc, id)?;
    if let Some(v) = op.get("region") {
        let crop = g.to_pdf().transform_rect_bbox(region(v, g)?);
        doc.get_dictionary_mut(id)
            .map_err(|e| e.to_string())?
            .set("CropBox", array(crop));
        return Ok(());
    }
    let mut sx = op["width"].as_f64().unwrap() / f64::from(g.width);
    let mut sy = op["height"].as_f64().unwrap() / f64::from(g.height);
    if g.angle % 180 != 0 {
        std::mem::swap(&mut sx, &mut sy)
    }
    let scale = Affine::scale_non_uniform(sx, sy);
    let page_box = scale.transform_rect_bbox(g.to_pdf().transform_rect_bbox(g.viewport()));
    let prefix = doc.add_object(Stream::new(
        dictionary! {},
        format!("q {sx} 0 0 {sy} 0 0 cm\n").into_bytes(),
    ));
    let mut contents = vec![Object::Reference(prefix)];
    contents.extend(doc.get_page_contents(id).into_iter().map(Object::Reference));
    contents.push(
        doc.add_object(Stream::new(dictionary! {}, b"\nQ\n".to_vec()))
            .into(),
    );
    let mut list = annotations(doc, id).unwrap_or_default();
    for obj in &mut list {
        let (reference, d) = doc.dereference(obj).map_err(|e| e.to_string())?;
        let mut d = d.as_dict().map_err(|e| e.to_string())?.clone();
        let area = rect(doc, &d, b"Rect").ok_or("Missing annotation rectangle")?;
        d.set("Rect", array(scale.transform_rect_bbox(area)));
        if d.has(b"InkList") || d.has(b"Path") {
            return Err("Resizing ink annotations is not supported".into());
        }
        for key in ["QuadPoints", "L", "Vertices", "CL", "RD"] {
            if !d.has(key.as_bytes()) {
                continue;
            }
            let coords = d
                .get_deref(key.as_bytes(), doc)
                .and_then(Object::as_array)
                .map_err(|e| e.to_string())?;
            let mut scaled = Vec::new();
            for (i, c) in coords.iter().enumerate() {
                scaled.push(Object::Real(
                    c.as_float().map_err(|e| e.to_string())?
                        * if i % 2 == 0 { sx as f32 } else { sy as f32 },
                ));
            }
            d.set(key, scaled);
        }
        if let Some(k) = reference {
            doc.set_object(k, d)
        } else {
            *obj = d.into()
        }
    }
    let page = doc.get_dictionary_mut(id).map_err(|e| e.to_string())?;
    page.set("Contents", contents);
    page.set("MediaBox", array(page_box));
    page.set("CropBox", array(page_box));
    for key in ["BleedBox", "TrimBox", "ArtBox"] {
        page.remove(key.as_bytes());
    }
    if !list.is_empty() {
        page.set("Annots", list)
    }
    Ok(())
}

fn annotate(
    doc: &mut Document,
    page: ObjectId,
    ids: &[ObjectId],
    op: &Value,
) -> Result<(), String> {
    let mut list = annotations(doc, page).unwrap_or_default();
    if let Some(n) = op["annotation"].as_f64() {
        let index = n as usize - 1;
        let a = list.get(index).ok_or("Unknown annotation")?;
        if doc
            .dereference(a)
            .and_then(|(_, o)| o.as_dict())
            .and_then(|d| d.get(b"Subtype"))
            .and_then(Object::as_name)
            .map_err(|e| e.to_string())?
            == b"Widget"
        {
            return Err("Use flatten to remove form widgets".into());
        }
        list.remove(index);
    } else {
        let g = Geometry::new(doc, page)?;
        let view = region(&op["region"], g)?;
        let transform = g.to_pdf();
        let r = transform.transform_rect_bbox(view);
        let kind = match op["op"].as_str().unwrap() {
            "link" => "Link",
            "highlight" => "Highlight",
            "underline" => "Underline",
            _ => "Text",
        };
        let mut d = dictionary! {"Type"=>"Annot","Subtype"=>kind,"Rect"=>array(r),"P"=>page,"F"=>4};
        if let Some(text) = op["text"].as_str() {
            d.set("Contents", lopdf::text_string(text))
        }
        if kind == "Link" {
            d.set("Border", vec![0.into(), 0.into(), 0.into()]);
            if let Some(uri) = op["uri"].as_str() {
                d.set(
                    "A",
                    dictionary! {"S"=>"URI","URI"=>Object::string_literal(uri)},
                )
            } else {
                let target = super::select(ids, &[op["target"].as_f64().unwrap() as u32])?[0];
                d.set("Dest", vec![Object::Reference(target), "Fit".into()]);
            }
        } else {
            let mut resources = dictionary! {};
            let paint = if kind == "Text" {
                format!(
                    "1 0.75 0 rg {} {} {} {} re f",
                    r.x0,
                    r.y0,
                    r.width(),
                    r.height()
                )
            } else {
                let pts = [
                    (view.x0, view.y0),
                    (view.x1, view.y0),
                    (view.x0, view.y1),
                    (view.x1, view.y1),
                ]
                .map(|p| transform * hayro::kurbo::Point::from(p));
                d.set(
                    "QuadPoints",
                    pts.iter()
                        .flat_map(|p| [Object::Real(p.x as f32), Object::Real(p.y as f32)])
                        .collect::<Vec<_>>(),
                );
                if kind == "Underline" {
                    let a = pts[2];
                    let b = pts[3];
                    format!(
                        "1 0 0 RG {} w {} {} m {} {} l S",
                        1. / g.unit,
                        a.x,
                        a.y,
                        b.x,
                        b.y
                    )
                } else {
                    resources.set("ExtGState",dictionary!{"GS"=>dictionary!{"Type"=>"ExtGState","ca"=>0.4,"BM"=>"Multiply"}});
                    format!(
                        "/GS gs 1 1 0 rg {} {} {} {} re f",
                        r.x0,
                        r.y0,
                        r.width(),
                        r.height()
                    )
                }
            };
            let ap=doc.add_object(Stream::new(dictionary!{"Type"=>"XObject","Subtype"=>"Form","BBox"=>array(r),"Resources"=>resources},paint.into_bytes()));
            d.set("AP", dictionary! {"N"=>ap});
        }
        list.push(doc.add_object(d).into());
    }
    doc.get_dictionary_mut(page)
        .map_err(|e| e.to_string())?
        .set("Annots", list);
    Ok(())
}

fn image(w: u32, h: u32, space: &str, data: Vec<u8>) -> Result<Stream, String> {
    let mut stream = Stream::new(
        dictionary! {"Type"=>"XObject","Subtype"=>"Image","Width"=>w,"Height"=>h,"ColorSpace"=>space,"BitsPerComponent"=>8},
        data,
    );
    stream.compress().map_err(|e| e.to_string())?;
    Ok(stream)
}

fn replace_image(doc: &mut Document, op: &Value) -> Result<(), String> {
    let id = (
        op["object"][0].as_f64().unwrap() as u32,
        op["object"][1].as_f64().unwrap() as u16,
    );
    let original = doc
        .get_object(id)
        .and_then(Object::as_stream)
        .map_err(|e| e.to_string())?;
    if original.dict.get(b"Subtype").and_then(Object::as_name).ok() != Some(b"Image")
        || original
            .dict
            .get(b"ImageMask")
            .and_then(Object::as_bool)
            .unwrap_or(false)
    {
        return Err("Not a replaceable raster image".into());
    }
    let data = asset(Path::new(op["path"].as_str().unwrap()))?;
    let dims = imagesize::blob_size(&data).map_err(|e| e.to_string())?;
    if dims.width.saturating_mul(dims.height) > 32_000_000 {
        return Err("Replacement exceeds 32 megapixels".into());
    }
    let pixels = image::load_from_memory(&data).map_err(|e| e.to_string())?;
    let (w, h) = (pixels.width(), pixels.height());
    let mut stream = image(w, h, "DeviceRGB", pixels.to_rgb8().into_raw())?;
    if pixels.color().has_alpha() {
        let alpha = pixels.into_rgba8().pixels().map(|p| p[3]).collect();
        let mask = doc.add_object(image(w, h, "DeviceGray", alpha)?);
        stream.dict.set("SMask", mask);
    }
    doc.set_object(id, stream);
    Ok(())
}

pub(super) fn replace_text(
    doc: &mut Document,
    targets: &[ObjectId],
    op: &Value,
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    let find = op["find"].as_str().unwrap();
    let replacement = op["text"].as_str().unwrap();
    let mut count = 0;
    for &id in targets {
        let mut content =
            Content::decode_strict(&streams::page_data(doc, id)?).map_err(|e| e.to_string())?;
        let resources = streams::resources(doc, id)?;
        let fonts = resources
            .get_deref(b"Font", doc)
            .and_then(Object::as_dict)
            .ok();
        let mut font = None;
        let mut stack = vec![];
        let mut changed = false;
        for operation in &mut content.operations {
            match operation.operator.as_str() {
                "q" => {
                    stack.push(font);
                    continue;
                }
                "Q" => {
                    font = stack.pop().flatten();
                    continue;
                }
                "Tf" => {
                    let name = operation
                        .operands
                        .first()
                        .ok_or("Missing font name")?
                        .as_name()
                        .map_err(|e| e.to_string())?;
                    font =
                        fonts.and_then(|d| d.get_deref(name, doc).and_then(Object::as_dict).ok());
                    continue;
                }
                "Tj" | "TJ" | "'" | "\"" => {}
                _ => continue,
            }
            let encoding = font
                .ok_or("Cannot resolve text font")?
                .get_font_encoding(doc)
                .map_err(|e| e.to_string())?;
            let Some(operand) = operation.operands.last_mut() else {
                continue;
            };
            let parts = match operand {
                Object::Array(a) => a.as_mut_slice(),
                _ => std::slice::from_mut(operand),
            };
            for part in parts {
                let Object::String(raw, _) = part else {
                    continue;
                };
                let text = Document::decode_text(&encoding, raw).map_err(|e| e.to_string())?;
                let hits = text.matches(find).count();
                if hits == 0 {
                    continue;
                }
                if text.contains('\u{fffd}') || text.len() + hits * replacement.len() > 16384 {
                    return Err("Cannot safely re-encode this text run".into());
                }
                let new = text.replace(find, replacement);
                let bytes = Document::encode_text(&encoding, &new);
                if Document::decode_text(&encoding, &bytes).ok().as_deref() != Some(new.as_str()) {
                    return Err("Replacement cannot be encoded with the original font".into());
                }
                *raw = bytes;
                changed = true;
                count += hits;
            }
        }
        if changed {
            let data = content.encode().map_err(|e| e.to_string())?;
            let stream = doc.add_object(Stream::new(dictionary! {}, data));
            doc.get_dictionary_mut(id)
                .map_err(|e| e.to_string())?
                .set("Contents", stream);
        }
    }
    if count == 0 {
        return Err("No match within a direct PDF text string".into());
    }
    warnings.push(format!("Replaced {count} occurrence(s) without reflow. Check spacing and embedded font coverage. This is not redaction"));
    Ok(())
}

fn rasterize(doc: &mut Document, op: &Value, warnings: &mut Vec<String>) -> Result<(), String> {
    let data = pages::save(std::mem::take(doc), None)?;
    let reader = Reader::new(Document::load_mem(&data).map_err(|e| e.to_string())?, data)?;
    let mut regions = vec![Vec::new(); reader.ids.len()];
    for v in op["regions"].as_array().into_iter().flatten() {
        let i = v["page"].as_f64().unwrap() as usize - 1;
        let id = *reader.ids.get(i).ok_or("Redaction page outside document")?;
        regions[i].push(region(v, Geometry::new(&reader.doc, id)?)?);
    }
    let mut result = Document::with_version("1.7");
    let root = result.new_object_id();
    let mut kids = Vec::new();
    let mut total = 0u64;
    let cache = RenderCache::new();
    let issues = Warnings::default();
    let dpi = op["dpi"].as_f64().unwrap_or(144.) as f32;
    for (i, &id) in reader.ids.iter().enumerate() {
        let g = Geometry::new(&reader.doc, id)?;
        let (w, h) = (g.width, g.height);
        let width = (w * dpi / 72.).ceil() as u32;
        let bitmap = reader.raster(&cache, i as u32 + 1, width, None, &issues)?;
        let height = u32::from(bitmap.height());
        total += u64::from(width) * u64::from(height);
        if total > 250_000_000 {
            return Err("Raster PDF exceeds 250 megapixels, reduce dpi or split first".into());
        }
        let mut rgb = Vec::with_capacity((width * height * 3) as usize);
        for px in bitmap.data_as_u8_slice().chunks_exact(4) {
            rgb.extend_from_slice(&px[..3])
        }
        let scale = Affine::scale_non_uniform(width as f64 / w as f64, height as f64 / h as f64);
        for r in &regions[i] {
            let b = scale.transform_rect_bbox(*r);
            let x0 = b.x0.floor() as u32;
            let x1 = (b.x1.ceil() as u32).min(width);
            for y in b.y0.floor() as u32..(b.y1.ceil() as u32).min(height) {
                rgb[((y * width + x0) * 3) as usize..((y * width + x1) * 3) as usize].fill(0)
            }
        }
        let picture = result.add_object(image(width, height, "DeviceRGB", rgb)?);
        let contents = result.add_object(Stream::new(
            dictionary! {},
            format!("q {w} 0 0 {h} 0 0 cm /PageImage Do Q").into_bytes(),
        ));
        let page=result.add_object(dictionary!{"Type"=>"Page","Parent"=>root,"MediaBox"=>array(g.viewport()),"Resources"=>dictionary!{"XObject"=>dictionary!{"PageImage"=>picture}},"Contents"=>contents});
        kids.push(Object::Reference(page));
        warnings.extend(
            issues
                .take()
                .into_iter()
                .map(|e| format!("Page {}: {e}", i + 1)),
        );
    }
    result.set_object(
        root,
        dictionary! {"Type"=>"Pages","Count"=>kids.len() as i64,"Kids"=>kids},
    );
    let catalog = result.add_object(dictionary! {"Type"=>"Catalog","Pages"=>root});
    result.trailer.set("Root", catalog);
    *doc = result;
    warnings.push(
        "Rasterized all pages. Only visible pixels remain. Check the copy before sharing".into(),
    );
    Ok(())
}

pub(super) fn apply(
    doc: &mut Document,
    op: &Value,
    ids: &[ObjectId],
    flatten: bool,
    warnings: &mut Vec<String>,
) -> Result<(), String> {
    let kind = op["op"].as_str().unwrap();
    let path = || Path::new(op["path"].as_str().unwrap());
    match kind {
        "insert" | "replace" => {
            let pos = op["page"].as_f64().unwrap() as usize - 1;
            if kind == "replace" && pos >= ids.len() {
                return Err("Replacement page outside document".into());
            }
            let mut other = super::open(path())?;
            pages::writable(&other)?;
            if flatten {
                super::forms::flatten(&mut other)?
            }
            let n = other.page_iter().count();
            if n == 0 {
                return Err("No pages to insert".into());
            }
            pages::insert(doc, [Ok(other)], Some(pos), warnings)?;
            if kind == "replace" {
                let keep = (1..=ids.len() + n)
                    .filter(|i| *i != pos + n + 1)
                    .map(|i| i as u32)
                    .collect::<Vec<_>>();
                pages::retain(doc, &keep, warnings)?
            }
            Ok(())
        }
        "attach" | "detach" => navigation::attachment(
            doc,
            op["name"].as_str().unwrap(),
            if kind == "attach" {
                Some(asset(path())?)
            } else {
                None
            },
        ),
        "replace_image" => replace_image(doc, op),
        "redact" | "sanitize" => rasterize(doc, op, warnings),
        _ => {
            let page = super::select(ids, &[op["page"].as_f64().unwrap() as u32])?[0];
            if kind == "bookmark" {
                let mut nav = Navigation::current(doc, ids)?;
                nav.add_bookmark(
                    op["title"].as_str().unwrap(),
                    page,
                    op["level"].as_f64().unwrap_or(1.) as usize,
                );
                nav.save(doc, ids)
            } else {
                annotate(doc, page, ids, op)
            }
        }
    }
}
