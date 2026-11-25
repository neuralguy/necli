use serde_json::{json, Value};

fn numeric(value: &Value, fallback: f64) -> f64 {
    value.as_f64().unwrap_or(fallback)
}
fn coordinate(emu: f64, scale: f64) -> f64 {
    emu / 9525.0 * scale
}
fn points(value: f64, scale: f64) -> f64 {
    value * 96.0 / 72.0 * scale
}

pub fn fill(source: &Value) -> Value {
    match source["type"].as_str().unwrap_or("none") {
        "none" => json!({"type":"none"}),
        "solid" => json!({"type":"solid","color":source["color"].as_str().unwrap_or("#000000")}),
        "gradient" => json!({"type":"gradient",
            "stops":source["stops"].as_array().map_or(json!([]),|v|json!(v)),
            "angle":source["angle"].as_f64().unwrap_or(0.0),
            "path":source["path"]}),
        "pattern" => json!({"type":"pattern",
            "fg":source["fg"].as_str().unwrap_or("#000000"),
            "bg":source["bg"].as_str().unwrap_or("#FFFFFF"),
            "preset":source["preset"].as_str().unwrap_or("pct5")}),
        "image" => json!({"type":"image","media_ref":source["media_ref"]}),
        _ => json!({"type":"none"}),
    }
}
pub fn stroke(source: &Value, scale: f64) -> Value {
    if !source.is_object() || source["fill"]["type"] == "none" {
        return Value::Null;
    }
    json!({
        "color":source["fill"]["color"].as_str().unwrap_or("#000000"),
        "width":coordinate(numeric(&source["width"],12700.0),scale).max(0.5),
        "dash":source["dash"],"cap":source["cap"],
        "head_end":source["head_end"],"tail_end":source["tail_end"]
    })
}
fn render_run(run: &Value, scale: f64) -> Value {
    let size = points(numeric(&run["font_size"], 18.0), scale);
    json!({
        "text":run["text"].as_str().unwrap_or(""),
        "font_size":size,
        "font_family":run["font_family"].as_str().unwrap_or("Aptos, Calibri, sans-serif"),
        "color":run["color"].as_str().unwrap_or("#000000"),
        "bold":run["bold"]==true,
        "italic":run["italic"]==true,
        "underline":run["underline"]==true,
        "letter_spacing":points(numeric(&run["letter_spacing"],0.0),scale)
    })
}
pub fn text_layout(body: &Value, width: f64, height: f64, scale: f64) -> Value {
    if !body.is_object() {
        return Value::Null;
    }
    let default_left = 91440.0;
    let default_top = 45720.0;
    let inset = &body["insets"];
    let l = coordinate(numeric(&inset["l"], default_left), scale);
    let t = coordinate(numeric(&inset["t"], default_top), scale);
    let r = coordinate(numeric(&inset["r"], default_left), scale);
    let b = coordinate(numeric(&inset["b"], default_top), scale);
    let available = (width - l - r).max(1.0);
    let mut cursor = t;
    let mut lines = Vec::new();

    if let Some(paras) = body["paragraphs"].as_array() {
        for (paragraph_index, paragraph) in paras.iter().enumerate() {
            let mut runs: Vec<Value> = Vec::new();
            let mut default_size = 18.0 * scale;
            if let Some(items) = paragraph["runs"].as_array() {
                for part in items {
                    let run = render_run(part, scale);
                    default_size = default_size.max(numeric(&run["font_size"], 0.0));
                    runs.push(run);
                }
            }
            let line_height = if paragraph["line_exact"].is_number() {
                points(numeric(&paragraph["line_exact"], 0.0), scale)
            } else {
                default_size * (numeric(&paragraph["line_height"], 120.0) / 100.0)
            };
            if paragraph["bullet"].is_object() && paragraph["bullet"]["type"] != "none" {
                let marker = if paragraph["bullet"]["type"] == "char" {
                    paragraph["bullet"]["char"].as_str().unwrap_or("•")
                } else {
                    "1."
                };
                runs.insert(
                    0,
                    json!({
                        "text":format!("{marker} "),"font_size":default_size,
                        "font_family":"Arial, sans-serif","color":"#000000",
                        "bold":false,"italic":false,"underline":false,"letter_spacing":0
                    }),
                );
            }
            let mut approx = (available / (4.0_f64.max(default_size * 0.52)))
                .floor()
                .max(1.0) as usize;
            if body["wrap"] == false {
                approx = runs
                    .iter()
                    .map(|r| r["text"].as_str().unwrap_or("").chars().count())
                    .sum::<usize>()
                    .max(1);
            }
            let mut wrapped: Vec<Vec<Value>> = vec![Vec::new()];
            let mut chars_in_line = 0usize;
            for run in runs {
                let parts = run["text"]
                    .as_str()
                    .unwrap_or("")
                    .split('\n')
                    .collect::<Vec<_>>();
                for (segment_index, part) in parts.iter().enumerate() {
                    if segment_index > 0 {
                        wrapped.push(Vec::new());
                        chars_in_line = 0;
                    }
                    let chars = part.chars().collect::<Vec<_>>();
                    let mut start = 0usize;
                    while start < chars.len() {
                        let mut capacity = approx.saturating_sub(chars_in_line);
                        if capacity == 0 {
                            wrapped.push(Vec::new());
                            chars_in_line = 0;
                            capacity = approx;
                        }
                        let end = (start + capacity).min(chars.len());
                        let piece = chars[start..end].iter().collect::<String>();
                        let mut entry = run.clone();
                        entry["text"] = json!(piece);
                        wrapped.last_mut().unwrap().push(entry);
                        chars_in_line += end - start;
                        start = end;
                        if start < chars.len() {
                            wrapped.push(Vec::new());
                            chars_in_line = 0;
                        }
                    }
                }
            }
            for line_runs in wrapped {
                lines.push(json!({
                    "x":l+coordinate(numeric(&paragraph["mar_l"],0.0),scale),
                    "y":cursor+default_size,
                    "height":line_height,
                    "runs":line_runs,
                    "align":paragraph["align"].as_str().unwrap_or("left"),
                    "paragraph_index":paragraph_index,
                }));
                cursor += line_height;
            }
            cursor += points(numeric(&paragraph["space_after"], 0.0), scale);
        }
    }
    let content_height = cursor - t;
    let shift = match body["anchor"].as_str() {
        Some("middle") => ((height - t - b - content_height) / 2.0).max(0.0),
        Some("bottom") => (height - t - b - content_height).max(0.0),
        _ => 0.0,
    };
    if shift != 0.0 {
        for line in &mut lines {
            line["y"] = json!(numeric(&line["y"], 0.0) + shift)
        }
    }
    json!({"insets":{"l":l,"t":t,"r":r,"b":b},
        "lines":lines,"height":content_height,"wrap":body["wrap"]!=false})
}
