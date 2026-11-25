use crate::{apply_operations, parse_deck, PptxArchive};
use crate::{quality, render};
use serde_json::{json, Value};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
static TEMP_SERIAL: AtomicU64 = AtomicU64::new(0);

// Write beside the destination and rename only after a successful write.
// A serialization/I/O failure must never truncate the user's original deck.
fn write_atomically(destination: &str, bytes: &[u8], overwrite: bool) -> Result<(), String> {
    let target = Path::new(destination);
    if !overwrite && target.exists() {
        return Err(format!("output already exists: {destination}"));
    }
    let parent = target
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    let filename = target
        .file_name()
        .ok_or("invalid output path")?
        .to_string_lossy();
    let mut temporary = None;
    for _ in 0..20 {
        let serial = TEMP_SERIAL.fetch_add(1, Ordering::Relaxed);
        let candidate = parent.join(format!(
            ".{filename}.pptx-engine-{}-{serial}.tmp",
            std::process::id()
        ));
        match fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&candidate)
        {
            Ok(file) => {
                temporary = Some((candidate, file));
                break;
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => continue,
            Err(e) => return Err(format!("{}: {e}", parent.display())),
        }
    }
    let (tmp, mut file) = temporary.ok_or("could not create unique temporary output")?;
    let result = (|| -> Result<(), String> {
        file.write_all(bytes)
            .map_err(|e| format!("{destination}: {e}"))?;
        file.sync_all().map_err(|e| format!("{destination}: {e}"))?;
        drop(file);
        // Do not delete the target before rename. This preserves atomicity
        // and reports an error on platforms that disallow replacing files.
        if !overwrite && target.exists() {
            return Err(format!("output already exists: {destination}"));
        }
        fs::rename(&tmp, target).map_err(|e| format!("{destination}: {e}"))?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    result
}

fn check_output(
    archive: &PptxArchive,
    command: &Value,
    baseline: Option<&Value>,
) -> Result<(), String> {
    if command["validateOutput"] == false {
        return Ok(());
    }
    let result = quality::validate(archive);
    let old_issues = baseline.and_then(|v| v["issues"].as_array());
    let added = result["issues"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|issue| issue["severity"] == "error")
        .filter(|issue| !old_issues.is_some_and(|old| old.contains(issue)))
        .collect::<Vec<_>>();
    if let Some(first) = added.first() {
        return Err(format!(
            "PPTX validation found {} new errors: {} in {}: {}",
            added.len(),
            first["code"].as_str().unwrap_or("unknown"),
            first["part"].as_str().unwrap_or("?"),
            first["detail"].as_str().unwrap_or("?")
        ));
    }
    // When the baseline has issues, preserve them in the file. The explicit
    // `validate` command still reports those issues to the user.
    Ok(())
}
fn path<'a>(value: &'a Value, key: &str) -> Result<&'a str, String> {
    value[key].as_str().ok_or(format!("{key} is required"))
}
fn save(bytes: &[u8], command: &Value) -> Result<Value, String> {
    if let Some(destination) = command["out"].as_str() {
        write_atomically(destination, bytes, command["overwrite"] != false)?;
    }
    Ok(json!({"ok":true,"bytes":bytes.len(),"out":command["out"]}))
}
fn read(command: &Value) -> Result<PptxArchive, String> {
    let path = path(command, "path")?;
    let bytes = fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    PptxArchive::open(&bytes)
}
pub fn handle(command: &Value) -> Result<Option<Value>, String> {
    let cmd = path(command, "cmd")?;
    match cmd {
        "quit" | "exit" => Ok(None),
        "new" => {
            let mut archive = PptxArchive::blank()?;
            let width = command["widthEmu"]
                .as_i64()
                .or_else(|| command["width_emu"].as_i64())
                .unwrap_or(12_192_000);
            let height = command["heightEmu"]
                .as_i64()
                .or_else(|| command["height_emu"].as_i64())
                .unwrap_or(6_858_000);
            if width != 12_192_000 || height != 6_858_000 {
                archive.set_slide_size(width, height)?
            }
            check_output(&archive, command, None)?;
            let bytes = archive.encode()?;
            Ok(Some(save(&bytes, command)?))
        }
        "parse" | "model" => {
            let archive = read(command)?;
            let model = parse_deck(&archive)?;
            Ok(Some(json!({"ok":true,"deck":model})))
        }
        "summary" | "overview" => {
            let archive = read(command)?;
            let deck = parse_deck(&archive)?;
            Ok(Some(quality::summary(&deck)))
        }
        "inspect" => {
            let archive = read(command)?;
            let deck = parse_deck(&archive)?;
            let idx = command["slideIndex"]
                .as_u64()
                .or_else(|| command["slide_index"].as_u64())
                .unwrap_or(0) as usize;
            let mut result = quality::inspect(&deck, idx, command["fullModel"] == true)?;
            if command["includeXml"] == true {
                let path = result["slide"]["path"]
                    .as_str()
                    .ok_or("slide.path missing")?;
                result["xml"] = json!(archive.xml(path)?);
            }
            Ok(Some(result))
        }
        "validate" => {
            let archive = read(command)?;
            Ok(Some(quality::validate(&archive)))
        }
        "slideXml" => {
            let archive = read(command)?;
            let slides = archive.slide_paths()?;
            let idx = command["slideIndex"]
                .as_u64()
                .or_else(|| command["slide_index"].as_u64())
                .unwrap_or(0) as usize;
            let source = archive.xml(slides.get(idx).ok_or("slide index out of range")?)?;
            Ok(Some(json!({"ok":true,"xml":source})))
        }
        "apply" | "save" => {
            let mut archive = read(command)?;
            let baseline = if command["validateOutput"] == false {
                None
            } else {
                Some(quality::validate(&archive))
            };
            let mut deck = parse_deck(&archive)?;
            let operations = command["operations"]
                .as_array()
                .ok_or("operations must be an array")?;
            let results = apply_operations(
                &mut archive,
                &mut deck,
                operations,
                command["atomic"].as_bool().unwrap_or(true),
            )?;
            check_output(&archive, command, baseline.as_ref())?;
            let bytes = archive.encode()?;
            let mut result = save(&bytes, command)?;
            result["results"] = json!(results);
            Ok(Some(result))
        }
        "renderSvg" | "svg" | "renderSlide" | "renderTree" => {
            let archive = read(command)?;
            let deck = parse_deck(&archive)?;
            let idx = command["slideIndex"]
                .as_u64()
                .or_else(|| command["slide_index"].as_u64())
                .unwrap_or(0) as usize;
            let width = command["fitWidthPx"]
                .as_u64()
                .or_else(|| command["fit_width_px"].as_u64())
                .unwrap_or(1280) as u32;
            if width == 0 || width > 10000 {
                return Err("fitWidthPx must be within 1..10000".into());
            }
            let tree = render::build_tree(&archive, &deck, idx, width)?;
            if cmd == "renderTree" || cmd == "renderSlide" {
                return Ok(Some(json!({"ok":true,"slide":tree})));
            }
            let svg = render::svg(&tree);
            if let Some(file) = command["out"].as_str() {
                write_atomically(file, svg.as_bytes(), command["overwrite"] != false)?
            }
            Ok(Some(json!({"ok":true,"svg":svg,"out":command["out"]})))
        }
        "renderPng" | "png" => {
            let archive = read(command)?;
            let deck = parse_deck(&archive)?;
            let idx = command["slideIndex"]
                .as_u64()
                .or_else(|| command["slide_index"].as_u64())
                .unwrap_or(0) as usize;
            let width = command["fitWidthPx"]
                .as_u64()
                .or_else(|| command["fit_width_px"].as_u64())
                .unwrap_or(1280) as u32;
            if width == 0 || width > 10000 {
                return Err("fitWidthPx must be within 1..10000".into());
            }
            let tree = render::build_tree(&archive, &deck, idx, width)?;
            let png = render::png(&tree)?;
            if let Some(path) = command["out"].as_str() {
                write_atomically(path, &png, command["overwrite"] != false)?;
            }
            Ok(Some(
                json!({"ok":true,"bytes":png.len(),"out":command["out"],
                "width":width,"height":tree["size"]["height"].as_f64().unwrap_or(0.0).round() as u32}),
            ))
        }
        _ => Ok(Some(
            json!({"ok":false,"error":format!("unknown PPTX command: {cmd}")}),
        )),
    }
}
