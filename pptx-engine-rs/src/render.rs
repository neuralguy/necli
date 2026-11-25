use crate::archive::PptxArchive;
use base64::Engine;
// Python html.escape(..., quote=True) also escapes quotes inside text nodes.
fn html_escape(value: &str) -> String {
    crate::xml::esc(value)
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}
use serde_json::{json, Value};
fn f(value: &Value) -> f64 {
    value.as_f64().unwrap_or(0.0)
}
fn coordinate(emu: &Value, scale: f64) -> f64 {
    f(emu) / 9525.0 * scale
}
pub fn build_tree(
    archive: &PptxArchive,
    deck: &Value,
    index: usize,
    width: u32,
) -> Result<Value, String> {
    let slide = deck["slides"]
        .as_array()
        .and_then(|s| s.get(index))
        .ok_or("slide index out of range")?;
    let size = &deck["size"];
    let slide_w = size["cx"].as_f64().ok_or("slide width missing")?;
    let slide_h = size["cy"].as_f64().ok_or("slide height missing")?;
    let scale = width as f64 / (slide_w / 9525.0);
    let bgcolor = if slide["background"].is_null() {
        json!({"type":"solid","color":"#FFFFFF"})
    } else {
        slide["background"].clone()
    };
    let bgcolor = crate::layout::fill(&bgcolor);
    let mut nodes = Vec::new();
    for object in slide["elements"]
        .as_array()
        .ok_or("slide elements missing")?
    {
        nodes.push(node(archive, object, scale));
    }
    Ok(
        json!({"slide_index":index,"size":{"scale":scale,"width":width,"height":coordinate(&json!(slide_h),scale)},
        "background":bgcolor,"nodes":nodes}),
    )
}
fn node(archive: &PptxArchive, object: &Value, scale: f64) -> Value {
    let rect = &object["transform"]["offset"];
    let width = coordinate(&rect["cx"], scale);
    let height = coordinate(&rect["cy"], scale);
    let mut out = json!({
        "id":object["id"],
        "type":object["type"],
        "name":object["name"],
        "box":{
            "x":coordinate(&rect["x"],scale),
            "y":coordinate(&rect["y"],scale),
            "width":width,"height":height
        },
        "rotation":f(&object["transform"]["rot"])/60000.0,
        "flip_h":object["transform"]["flip_h"],
        "flip_v":object["transform"]["flip_v"],
        "fill":crate::layout::fill(&object["fill"]),
        "stroke":crate::layout::stroke(&object["stroke"],scale),
        "opacity":object["opacity"].as_f64().unwrap_or(1.0)
    });
    match object["type"].as_str().unwrap_or("") {
        "shape" | "text" => {
            out["geometry"] = json!(object["preset_geometry"].as_str().unwrap_or("rect"));
            out["adjust"] = object["adjust"].clone();
            out["text"] = crate::layout::text_layout(&object["text"], width, height, scale);
        }
        "picture" => {
            out["media_ref"] = object["media_ref"].clone();
            out["src_rect"] = object["src_rect"].clone();
            out["data_uri"] = Value::Null;
            if let Some(media) = object["media_ref"].as_str() {
                if let Some(data) = archive.bytes(media).filter(|v| !v.is_empty()) {
                    let mime = match media
                        .rsplit('.')
                        .next()
                        .unwrap_or("")
                        .to_ascii_lowercase()
                        .as_str()
                    {
                        "jpg" | "jpeg" => "image/jpeg",
                        "png" => "image/png",
                        "gif" => "image/gif",
                        "svg" => "image/svg+xml",
                        "webp" => "image/webp",
                        _ => "application/octet-stream",
                    };
                    out["data_uri"] = json!(format!(
                        "data:{mime};base64,{}",
                        base64::engine::general_purpose::STANDARD.encode(data)
                    ));
                }
            }
        }
        "group" => {
            out["children"] = json!(object["children"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|child| node(archive, child, scale))
                .collect::<Vec<_>>());
        }
        "table" => {
            let columns = object["col_widths"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|v| coordinate(v, scale))
                .collect::<Vec<_>>();
            let rows = object["row_heights"]
                .as_array()
                .into_iter()
                .flatten()
                .map(|v| coordinate(v, scale))
                .collect::<Vec<_>>();
            let mut cells = Vec::new();
            for (row_index, row) in object["rows"].as_array().into_iter().flatten().enumerate() {
                let mut rendered_row = Vec::new();
                for (col_index, cell) in row.as_array().into_iter().flatten().enumerate() {
                    let w = columns.get(col_index).copied().unwrap_or(0.0);
                    let h = rows.get(row_index).copied().unwrap_or(0.0);
                    rendered_row.push(json!({
                        "text":crate::layout::text_layout(&cell["text"],w,h,scale),
                        "fill":crate::layout::fill(&cell["fill"]),
                        "merged":cell["merged"]==true,
                        "grid_span":cell["grid_span"].as_i64().unwrap_or(1),
                        "row_span":cell["row_span"].as_i64().unwrap_or(1)
                    }));
                }
                cells.push(rendered_row);
            }
            out["columns"] = json!(columns);
            out["rows"] = json!(rows);
            out["cells"] = json!(cells);
        }
        "chart" => {
            out["chart"] = if object["chart"].is_object() {
                object["chart"].clone()
            } else {
                json!({})
            };
        }
        _ => {
            out["kind"] = json!(object["kind"].as_str().unwrap_or("unknown"));
        }
    }
    out
}
fn text_svg(layout: &Value, x: f64, y: f64, width: f64) -> String {
    let mut output = String::new();
    for line in layout["lines"].as_array().into_iter().flatten() {
        let align = line["align"].as_str().unwrap_or("left");
        let dx = match align {
            "center" => x + width / 2.0,
            "right" => x + width - f(&layout["insets"]["r"]),
            _ => x + f(&line["x"]),
        };
        let anchor = match align {
            "center" => "middle",
            "right" => "end",
            _ => "start",
        };
        let mut runs = String::new();
        for run in line["runs"].as_array().into_iter().flatten() {
            let family = html_escape(
                run["font_family"]
                    .as_str()
                    .unwrap_or("Aptos, Calibri, sans-serif"),
            );
            let size = f(&run["font_size"]);
            let color = html_escape(run["color"].as_str().unwrap_or("#000000"));
            let mut attrs =
                format!("font-family=\"{family}\" font-size=\"{size:.2}\" fill=\"{color}\"");
            if run["bold"] == true {
                attrs.push_str(" font-weight=\"700\"");
            }
            if run["italic"] == true {
                attrs.push_str(" font-style=\"italic\"");
            }
            if f(&run["letter_spacing"]) != 0.0 {
                attrs.push_str(&format!(
                    " letter-spacing=\"{:.2}\"",
                    f(&run["letter_spacing"])
                ));
            }
            let decoration = if run["underline"] == true {
                " text-decoration=\"underline\""
            } else {
                ""
            };
            let visible = html_escape(run["text"].as_str().unwrap_or(""));
            runs.push_str(&format!("<tspan {attrs}{decoration}>{visible}</tspan>"));
        }
        let yy = y + f(&line["y"]);
        output.push_str(&format!(
            "<text x=\"{dx:.3}\" y=\"{yy:.3}\" text-anchor=\"{anchor}\">{runs}</text>"
        ));
    }
    output
}

fn svg_style(fill: &Value, stroke: &Value, opacity: f64) -> String {
    let mut out = match fill["type"].as_str().unwrap_or("none") {
        "solid" => format!(
            "fill=\"{}\"",
            html_escape(fill["color"].as_str().unwrap_or("#000000"))
        ),
        "none" => "fill=\"none\"".to_string(),
        _ => format!(
            "fill=\"{}\"",
            html_escape(fill["bg"].as_str().unwrap_or("#FFFFFF"))
        ),
    };
    if stroke.is_object() {
        out.push_str(&format!(
            " stroke=\"{}\" stroke-width=\"{:.2}\"",
            html_escape(stroke["color"].as_str().unwrap_or("#000000")),
            f(&stroke["width"])
        ));
        let dash = match stroke["dash"].as_str() {
            Some("dash") => "6 3",
            Some("dot") => "2 3",
            Some("dashDot") => "6 3 2 3",
            _ => "",
        };
        if !dash.is_empty() {
            out.push_str(&format!(" stroke-dasharray=\"{dash}\""));
        }
    } else {
        out.push_str(" stroke=\"none\"");
    }
    if opacity < 0.999 {
        out.push_str(&format!(" opacity=\"{:.3}\"", opacity.clamp(0.0, 1.0)));
    }
    out
}

fn svg_transform(node: &Value) -> String {
    let rot = f(&node["rotation"]);
    let flip_h = node["flip_h"] == true;
    let flip_v = node["flip_v"] == true;
    if rot == 0.0 && !flip_h && !flip_v {
        return String::new();
    }
    let b = &node["box"];
    let (x, y, w, h) = (f(&b["x"]), f(&b["y"]), f(&b["width"]), f(&b["height"]));
    let mut transforms = Vec::new();
    if rot != 0.0 {
        transforms.push(format!(
            "rotate({rot:.3} {:.3} {:.3})",
            x + w / 2.0,
            y + h / 2.0
        ));
    }
    if flip_h {
        transforms.push(format!("translate({:.3} 0) scale(-1 1)", 2.0 * x + w));
    }
    if flip_v {
        transforms.push(format!("translate(0 {:.3}) scale(1 -1)", 2.0 * y + h));
    }
    format!(" transform=\"{}\"", transforms.join(" "))
}

fn shape_svg(n: &Value, definitions: &mut Vec<String>) -> String {
    let b = &n["box"];
    let (x, y, w, h) = (
        f(&b["x"]),
        f(&b["y"]),
        f(&b["width"]).max(0.0),
        f(&b["height"]).max(0.0),
    );
    let mut fill = n["fill"].clone();
    let opacity = n["opacity"].as_f64().unwrap_or(1.0);
    if fill["type"] == "gradient" && fill["stops"].as_array().is_some_and(|s| !s.is_empty()) {
        let gradient_id = format!("g-{}", n["id"].as_str().unwrap_or(""));
        let mut stops = String::new();
        for stop in fill["stops"].as_array().into_iter().flatten() {
            stops.push_str(&format!(
                "<stop offset=\"{:.1}%\" stop-color=\"{}\"/>",
                f(&stop["pos"]) * 100.0,
                html_escape(stop["color"].as_str().unwrap_or("#000000"))
            ));
        }
        definitions.push(format!("<linearGradient id=\"{}\" gradientTransform=\"rotate({:.2})\">{stops}</linearGradient>",
            html_escape(&gradient_id), f(&fill["angle"])));
        fill = json!({"type":"solid","color":format!("url(#{gradient_id})")});
    }
    let style = svg_style(&fill, &n["stroke"], opacity);
    let geometry = n["geometry"].as_str().unwrap_or("rect");
    let element = match geometry {
        "ellipse" | "arc" | "pie" | "chord" => format!("<ellipse cx=\"{:.3}\" cy=\"{:.3}\" rx=\"{:.3}\" ry=\"{:.3}\" {style}/>",x+w/2.0,y+h/2.0,w/2.0,h/2.0),
        "roundRect" | "round1Rect" | "round2SameRect" | "snip1Rect" | "snip2SameRect" => format!("<rect x=\"{x:.3}\" y=\"{y:.3}\" width=\"{w:.3}\" height=\"{h:.3}\" rx=\"{:.3}\" {style}/>",w.min(h)*0.12),
        "triangle" | "rtTriangle" => format!("<path d=\"M {:.3} {y:.3} L {:.3} {:.3} L {x:.3} {:.3} Z\" {style}/>",x+w/2.0,x+w,y+h,y+h),
        "line" | "straightConnector1" => format!("<line x1=\"{x:.3}\" y1=\"{y:.3}\" x2=\"{:.3}\" y2=\"{:.3}\" {style}/>",x+w,y+h),
        "diamond" => format!("<path d=\"M {:.3} {y:.3} L {:.3} {:.3} L {:.3} {:.3} L {x:.3} {:.3} Z\" {style}/>",x+w/2.0,x+w,y+h/2.0,x+w/2.0,y+h,y+h/2.0),
        _ => format!("<rect x=\"{x:.3}\" y=\"{y:.3}\" width=\"{w:.3}\" height=\"{h:.3}\" {style}/>")
    };
    format!(
        "<g{}>{}{}</g>",
        svg_transform(n),
        element,
        text_svg(&n["text"], x, y, w)
    )
}

fn picture_svg(n: &Value, definitions: &mut Vec<String>) -> String {
    let b = &n["box"];
    let (mut x, mut y, w, h) = (f(&b["x"]), f(&b["y"]), f(&b["width"]), f(&b["height"]));
    let Some(uri) = n["data_uri"].as_str().filter(|v| !v.is_empty()) else {
        return format!("<rect x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" fill=\"#E5E7EB\" stroke=\"#9CA3AF\"/><text x=\"{}\" y=\"{}\" font-size=\"14\" fill=\"#374151\">Image unavailable</text>",x+8.0,y+20.0);
    };
    let mut rw = w;
    let mut rh = h;
    let mut clip = String::new();
    if n["src_rect"].is_object() {
        let crop = &n["src_rect"];
        let left = f(&crop["l"]).clamp(0.0, 1.0);
        let right = f(&crop["r"]).clamp(0.0, 1.0);
        let top = f(&crop["t"]).clamp(0.0, 1.0);
        let bottom = f(&crop["b"]).clamp(0.0, 1.0);
        rw = w / (1.0 - left - right).max(0.001);
        rh = h / (1.0 - top - bottom).max(0.001);
        x -= left * rw;
        y -= top * rh;
        let id = format!("clip-{}", n["id"].as_str().unwrap_or(""));
        definitions.push(format!("<clipPath id=\"{}\"><rect x=\"{:.3}\" y=\"{:.3}\" width=\"{w:.3}\" height=\"{h:.3}\"/></clipPath>",html_escape(&id),f(&b["x"]),f(&b["y"])));
        clip = format!(" clip-path=\"url(#{})\"", html_escape(&id));
    }
    format!("<g{}{clip}><image x=\"{x:.3}\" y=\"{y:.3}\" width=\"{rw:.3}\" height=\"{rh:.3}\" href=\"{}\" preserveAspectRatio=\"xMidYMid slice\" opacity=\"{:.3}\"/></g>",
        svg_transform(n),html_escape(uri),n["opacity"].as_f64().unwrap_or(1.0))
}

fn table_svg(n: &Value) -> String {
    let mut out = String::new();
    let b = &n["box"];
    let mut y = f(&b["y"]);
    for (i, height) in n["rows"].as_array().into_iter().flatten().enumerate() {
        let hh = f(height);
        let mut x = f(&b["x"]);
        for (j, width) in n["columns"].as_array().into_iter().flatten().enumerate() {
            let ww = f(width);
            let cell = &n["cells"][i][j];
            if cell["merged"] != true {
                let color = if cell["fill"]["type"] == "solid" {
                    cell["fill"]["color"].as_str().unwrap_or("#FFFFFF")
                } else {
                    "#FFFFFF"
                };
                out.push_str(&format!("<rect x=\"{x:.3}\" y=\"{y:.3}\" width=\"{ww:.3}\" height=\"{hh:.3}\" fill=\"{}\" stroke=\"#6B7280\" stroke-width=\"0.8\"/>",html_escape(color)));
                out.push_str(&text_svg(&cell["text"], x, y, ww));
            }
            x += ww;
        }
        y += hh;
    }
    out
}

fn chart_svg(n: &Value) -> String {
    let b = &n["box"];
    let (x, y, w, h) = (f(&b["x"]), f(&b["y"]), f(&b["width"]), f(&b["height"]));
    let mut out = format!("<rect x=\"{x:.3}\" y=\"{y:.3}\" width=\"{w:.3}\" height=\"{h:.3}\" fill=\"#FFFFFF\" stroke=\"#A0A0A0\"/>");
    let values: Vec<f64> = n["chart"]["series"]
        .as_array()
        .into_iter()
        .flatten()
        .flat_map(|series| series["values"].as_array().into_iter().flatten())
        .filter_map(Value::as_f64)
        .collect();
    let mut largest = values.iter().copied().reduce(f64::max).unwrap_or(1.0);
    if largest == 0.0 {
        largest = 1.0;
    }
    if let Some(title) = n["chart"]["title"].as_str().filter(|s| !s.is_empty()) {
        out.push_str(&format!("<text x=\"{:.3}\" y=\"{:.3}\" text-anchor=\"middle\" font-size=\"14\" font-weight=\"700\">{}</text>", x+w/2.0, y+20.0,html_escape(title)));
    }
    let count = values.len().max(1) as f64;
    let gap = w * 0.1 / count;
    let bar_width = (w * 0.8 / count - gap).max(2.0);
    for (i, v) in values.iter().enumerate() {
        let bh = *v / largest * (h * 0.72);
        let bx = x + w * 0.1 + i as f64 * (bar_width + gap);
        let by = y + h * 0.88 - bh;
        out.push_str(&format!("<rect x=\"{bx:.3}\" y=\"{by:.3}\" width=\"{bar_width:.3}\" height=\"{bh:.3}\" fill=\"#4472C4\"/>"));
    }
    out
}

fn item_svg(n: &Value, definitions: &mut Vec<String>) -> String {
    match n["type"].as_str().unwrap_or("") {
        "shape" | "text" => shape_svg(n, definitions),
        "picture" => picture_svg(n, definitions),
        "group" => n["children"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|child| item_svg(child, definitions))
            .collect(),
        "table" => table_svg(n),
        "chart" => chart_svg(n),
        _ => {
            let b = &n["box"];
            let (x, y, w, h) = (f(&b["x"]), f(&b["y"]), f(&b["width"]), f(&b["height"]));
            format!("<rect x=\"{x}\" y=\"{y}\" width=\"{w}\" height=\"{h}\" fill=\"#F3F4F6\" stroke=\"#9CA3AF\"/><text x=\"{}\" y=\"{}\" font-size=\"12\" fill=\"#4B5563\">{}</text>",x+4.0,y+16.0,html_escape(n["kind"].as_str().unwrap_or("unsupported")))
        }
    }
}
pub fn svg(tree: &Value) -> String {
    let width = f(&tree["size"]["width"]);
    let height = f(&tree["size"]["height"]);
    let bg = if tree["background"]["type"] == "solid" {
        tree["background"]["color"].as_str().unwrap_or("#FFFFFF")
    } else {
        "#FFFFFF"
    };
    let mut definitions = Vec::new();
    let mut nodes = String::new();
    for n in tree["nodes"].as_array().into_iter().flatten() {
        nodes.push_str(&item_svg(n, &mut definitions));
    }
    let defs = if definitions.is_empty() {
        String::new()
    } else {
        format!("<defs>{}</defs>", definitions.join(""))
    };
    format!("<svg xmlns=\"http://www.w3.org/2000/svg\" xmlns:xlink=\"http://www.w3.org/1999/xlink\" width=\"{width:.0}\" height=\"{height:.0}\" viewBox=\"0 0 {width:.3} {height:.3}\">{defs}<rect width=\"100%\" height=\"100%\" fill=\"{}\"/>{nodes}</svg>",html_escape(bg))
}

pub fn png(tree: &Value) -> Result<Vec<u8>, String> {
    let width = f(&tree["size"]["width"]).round().max(1.0) as u32;
    let height = f(&tree["size"]["height"]).round().max(1.0) as u32;
    if width > 10_000 || height > 10_000 || u64::from(width) * u64::from(height) > 50_000_000 {
        return Err(format!(
            "PNG preview dimensions {width}x{height} exceed safety limit"
        ));
    }
    let svg = svg(tree);
    let mut options = resvg::usvg::Options::default();
    // Font lookup is local and performed inside the Rust renderer.
    options.fontdb_mut().load_system_fonts();
    let drawing = resvg::usvg::Tree::from_str(&svg, &options)
        .map_err(|e| format!("SVG render tree invalid: {e}"))?;
    let width = f(&tree["size"]["width"]).round().max(1.0) as u32;
    let height = f(&tree["size"]["height"]).round().max(1.0) as u32;
    if width > 10_000 || height > 10_000 || u64::from(width) * u64::from(height) > 50_000_000 {
        return Err(format!(
            "PNG preview dimensions {width}x{height} exceed safety limit"
        ));
    }
    let mut pixmap =
        resvg::tiny_skia::Pixmap::new(width, height).ok_or("could not allocate PNG canvas")?;
    resvg::render(
        &drawing,
        resvg::tiny_skia::Transform::identity(),
        &mut pixmap.as_mut(),
    );
    pixmap.encode_png().map_err(|e| e.to_string())
}
