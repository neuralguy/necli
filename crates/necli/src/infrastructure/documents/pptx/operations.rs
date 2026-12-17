use super::engine::PptxDocument;
use serde_json::{json, Value};
use std::path::Path;
pub fn apply_operation(
    doc: &mut PptxDocument,
    op: &Value,
    source: Option<&Path>,
) -> Result<Value, String> {
    let name = op["op"].as_str().ok_or("missing op")?;
    let index = op["slide_index"].as_u64().unwrap_or(0) as usize;
    match name {
        "duplicate_slide" => {
            let slide =
                doc.duplicate_slide(index, op["clear_text"] == true, op["copy_notes"] == true)?;
            return Ok(json!({"op":name,"slide_index":index+1,"path":slide.path}));
        }
        "insert_blank_slide" => {
            let slide = doc.insert_blank_slide(index)?;
            return Ok(json!({"op":name,"slide_index":index,"path":slide.path}));
        }
        "delete_slide" => {
            let slide = doc.delete_slide(index)?;
            return Ok(json!({"op":name,"path":slide.path}));
        }
        "move_slide" => {
            let from = op["from_index"].as_u64().ok_or("missing from_index")? as usize;
            let to = op["to_index"].as_u64().ok_or("missing to_index")? as usize;
            doc.move_slide(from, to)?;
            return Ok(json!({"op":name,"from_index":from,"to_index":to}));
        }
        "replace_all" => {
            let count = doc.replace_all(
                op["search"].as_str().ok_or("missing search")?,
                op["replacement"].as_str().unwrap_or(""),
                op["case_sensitive"].as_bool().unwrap_or(true),
            )?;
            return Ok(json!({"op":name,"replacements":count}));
        }
        "delete_element" => {
            let id = op["element_id"].as_str().ok_or("missing element_id")?;
            if !doc.delete_element(index, id)? {
                return Err(format!("element not found: {id}"));
            }
            return Ok(json!({"op":name,"deleted":true}));
        }
        "set_text" | "set_font" | "set_fill" | "set_stroke" | "transform" | "set_transform" => {
            let id = op["element_id"].as_str().ok_or("missing element_id")?;
            let e = match name {
                "set_text" => doc.set_text(
                    index,
                    id,
                    op["text"].as_str().unwrap_or(""),
                    op["replace_all"].as_bool().unwrap_or(true),
                )?,
                "set_font" => doc.set_font(index, id, &op["patch"])?,
                "set_fill" => doc.set_fill(index, id, op.get("fill").ok_or("missing fill")?)?,
                "set_stroke" => doc.set_stroke(index, id, &op["stroke"])?,
                _ => doc.transform(index, id, &op["patch"])?,
            };
            return Ok(json!({"op":name,"element_id":e.id}));
        }
        "set_alt_text" | "set_hyperlink" => {
            let id = op["element_id"].as_str().ok_or("missing element_id")?;
            let e = if name == "set_alt_text" {
                doc.set_alt_text(index, id, op["text"].as_str().ok_or("missing text")?)?
            } else {
                doc.set_hyperlink(
                    index,
                    id,
                    op["url"].as_str(),
                    op["target_slide"].as_u64().map(|i| i as usize),
                )?
            };
            return Ok(json!({"op":name,"element_id":e.id}));
        }

        "add_text" | "add_shape" | "add_connector" | "add_table" | "add_chart"
        | "set_chart_data" => {
            let e = match name {
                "add_text" => doc.add_text(index, op)?,
                "add_shape" => doc.add_shape(index, op)?,
                "add_connector" => doc.add_connector(index, op)?,
                "add_chart" => doc.add_chart(index, op)?,
                "set_chart_data" => doc.set_chart_data(
                    index,
                    op["element_id"].as_str().ok_or("missing element_id")?,
                    op["categories"].as_array().ok_or("missing categories")?,
                    op["series"].as_array().ok_or("missing series")?,
                )?,
                _ => doc.add_table(index, op)?,
            };
            return Ok(json!({"op":name,"element_id":e.id}));
        }
        "set_text_frame"
        | "set_paragraph_format"
        | "edit_table_cell"
        | "insert_table_band"
        | "delete_table_band"
        | "set_table_dimensions"
        | "merge_table_cells"
        | "unmerge_table_cells"
        | "reorder_element"
        | "set_picture_crop"
        | "set_picture_opacity" => {
            let id = op["element_id"].as_str().ok_or("missing element_id")?;
            let number = |key: &str| {
                op[key]
                    .as_u64()
                    .and_then(|n| usize::try_from(n).ok())
                    .ok_or_else(|| format!("missing {key}"))
            };
            let dimensions = |key: &str| -> Result<Option<Vec<i64>>, String> {
                serde_json::from_value(op[key].clone()).map_err(|e| e.to_string())
            };
            let e = match name {
                "set_text_frame" => doc.set_text_frame(index, id, &op["patch"])?,
                "set_paragraph_format" => doc.set_paragraph_format(
                    index,
                    id,
                    &op["patch"],
                    op["paragraph_indices"].as_array().map(Vec::as_slice),
                )?,
                "edit_table_cell" => {
                    doc.edit_table_cell(index, id, number("row")?, number("column")?, op)?
                }
                "insert_table_band" | "delete_table_band" => doc.change_table_grid(
                    index,
                    id,
                    op["axis"].as_str().ok_or("missing axis")?,
                    number("index")?,
                    op["size"].as_i64(),
                )?,
                "set_table_dimensions" => doc.set_table_dimensions(
                    index,
                    id,
                    dimensions("col_widths")?,
                    dimensions("row_heights")?,
                )?,
                "merge_table_cells" | "unmerge_table_cells" => doc.merge_table_cells(
                    index,
                    id,
                    number("row")?,
                    number("column")?,
                    op,
                    name == "unmerge_table_cells",
                )?,
                "reorder_element" => doc.reorder_element(index, id, number("to_index")?)?,
                "set_picture_crop" => doc.set_picture_crop(index, id, &op["src_rect"])?,
                _ => doc.set_picture_opacity(
                    index,
                    id,
                    op["opacity"]
                        .as_f64()
                        .ok_or("opacity must be a finite number")?,
                )?,
            };
            return Ok(json!({"op":name,"element_id":e.id}));
        }
        "align_elements" | "distribute_elements" | "group" | "ungroup" => {
            let ids = if name == "ungroup" {
                vec![]
            } else {
                serde_json::from_value::<Vec<String>>(op["element_ids"].clone())
                    .map_err(|e| e.to_string())?
            };
            if name == "group" {
                let group = doc.group(index, &ids, op["name"].as_str())?;
                return Ok(
                    json!({"op":name,"element_id":group.id,"children":group.children.iter().map(|e|&e.id).collect::<Vec<_>>()}),
                );
            }
            let elements = if name == "ungroup" {
                doc.ungroup(
                    index,
                    op["element_id"].as_str().ok_or("missing element_id")?,
                )?
            } else {
                doc.arrange_elements(
                    index,
                    &ids,
                    op["mode"].as_str().ok_or("missing mode")?,
                    op["reference"].as_str().unwrap_or("selection"),
                )?
            };
            return Ok(
                json!({"op":name,"element_ids":elements.iter().map(|e|&e.id).collect::<Vec<_>>()}),
            );
        }
        "add_picture" | "replace_picture" => {
            use base64::{engine::general_purpose::STANDARD, Engine};
            let ext = op["extension"].as_str().unwrap_or("png");
            let (data, ext) = if let Some(raw) = op["image_path"].as_str() {
                let path = match source {
                    Some(source) => {
                        crate::infrastructure::tools::files::office_json::resolve_json_asset(
                            raw, source,
                        )?
                    }
                    None => crate::application::workspace_context::resolve_path(raw, None)
                        .map_err(|e| e.to_string())?,
                };
                (
                    std::fs::read(&path).map_err(|e| e.to_string())?,
                    path.extension()
                        .and_then(|s| s.to_str())
                        .unwrap_or(ext)
                        .to_string(),
                )
            } else {
                (
                    STANDARD
                        .decode(op["data_base64"].as_str().ok_or("missing image data")?)
                        .map_err(|e| e.to_string())?,
                    ext.to_string(),
                )
            };
            let e = if name == "replace_picture" {
                doc.replace_picture(
                    index,
                    op["element_id"].as_str().ok_or("missing element_id")?,
                    &data,
                    &ext,
                )?
            } else {
                doc.add_picture(index, &data, &ext, op)?
            };
            return Ok(json!({"op":name,"element_id":e.id,"media_ref":e.media_ref}));
        }
        "set_slide_background" => {
            doc.set_slide_background(index, op["color"].as_str(), &op["fill"])?
        }
        "set_slide_layout" => {
            doc.set_slide_layout(index, op["layout"].as_str().ok_or("missing layout")?)?
        }
        "set_slide_name" => {
            doc.set_slide_name(index, op["name"].as_str().ok_or("missing name")?)?
        }
        "set_slide_transition" => doc.set_slide_transition(
            index,
            op["effect"].as_str().ok_or("missing effect")?,
            op["speed"].as_str().unwrap_or("fast"),
            op["direction"].as_str(),
        )?,
        "set_slide_hidden" => {
            doc.set_slide_hidden(index, op["hidden"].as_bool().unwrap_or(true))?
        }
        "set_slide_size" => {
            doc.set_slide_size(
                op["cx"].as_i64().ok_or("missing cx")?,
                op["cy"].as_i64().ok_or("missing cy")?,
            )?;
            return Ok(json!({"op":name,"cx":op["cx"],"cy":op["cy"]}));
        }
        "set_speaker_notes" => {
            doc.set_speaker_notes(index, op["text"].as_str().ok_or("missing text")?)?
        }
        _ => return Err(format!("unsupported operation: {name}")),
    }
    Ok(json!({"op":name,"slide_index":index}))
}
pub fn apply_operations(
    doc: &mut PptxDocument,
    ops: &[Value],
    atomic: bool,
    source: Option<&Path>,
) -> Result<Vec<Value>, String> {
    let before = atomic.then(|| doc.clone());
    let mut results = vec![];
    for (index, op) in ops.iter().enumerate() {
        match apply_operation(doc, op, source) {
            Ok(mut entry) => {
                entry["index"] = json!(index);
                results.push(entry)
            }
            Err(e) => {
                if let Some(before) = before {
                    *doc = before;
                }
                return Err(format!(
                    "operation {index} ({}) failed: {e}",
                    op["op"].as_str().unwrap_or("<unknown>")
                ));
            }
        }
    }
    Ok(results)
}
