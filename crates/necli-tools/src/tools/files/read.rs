use crate::{
    application::{
        lines::{is_eol, split_keep_ends},
        splitlines,
        workspace_context::{checked_path, resolve_path},
    },
    core::{
        model_mapper::value_text,
        models::{
            agent::AgentMode,
            effects::ResourceEffect,
            permission::{PermissionRequest, RiskAssessment},
            tools::{ToolCall, ToolDescriptor, ToolPolicy, ToolResult},
        },
    },
    infrastructure::{
        configuration::logger::logger,
        persistence::session_payloads::SessionPayloads,
        tools::runtime::catalog::{RegisteredTool, ToolHandler},
    },
};
use calamine::{open_workbook_auto, Data, Reader};
use necli_documents::{pdf, rows_to_markdown};
use serde_json::{json, Value};
use std::{
    fs::{self, File},
    io::{BufRead, BufReader, Cursor},
    path::Path,
    sync::LazyLock,
};

const DEFAULT_MAX_CHARS: usize = 100_000;
const IMAGE_SUFFIXES: &[&str] = &[
    ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp",
];
const TEXT_SUFFIXES: &[&str] = &[
    ".asm",
    ".bat",
    ".c",
    ".cc",
    ".cfg",
    ".clj",
    ".cmake",
    ".conf",
    ".cpp",
    ".cs",
    ".css",
    ".cxx",
    ".dart",
    ".diff",
    ".env",
    ".erl",
    ".ex",
    ".exs",
    ".fish",
    ".go",
    ".gradle",
    ".groovy",
    ".h",
    ".hpp",
    ".hs",
    ".htm",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsonc",
    ".jsonl",
    ".jsx",
    ".kt",
    ".kts",
    ".lock",
    ".log",
    ".lua",
    ".m",
    ".md",
    ".mdx",
    ".mjs",
    ".mm",
    ".patch",
    ".php",
    ".pl",
    ".properties",
    ".ps1",
    ".py",
    ".pyi",
    ".r",
    ".rb",
    ".rs",
    ".rst",
    ".scala",
    ".scss",
    ".service",
    ".sh",
    ".sql",
    ".srt",
    ".svelte",
    ".svg",
    ".swift",
    ".tex",
    ".tf",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vue",
    ".xml",
    ".yaml",
    ".yml",
    ".zig",
];
const TEXT_FILENAMES: &[&str] = &[
    ".bashrc",
    ".dockerignore",
    ".editorconfig",
    ".env",
    ".env.example",
    ".env.local",
    ".gitattributes",
    ".gitconfig",
    ".gitignore",
    ".npmrc",
    ".python-version",
    ".zshrc",
];
const EXTRACTORS: &[&str] = &[
    ".csv", ".docx", ".ipynb", ".pdf", ".pptx", ".tsv", ".xlsm", ".xlsx",
];

/// Parse CSV with permissive Excel-style quote handling and an explicit delimiter.
fn csv_records(input: &str, separator: char) -> Vec<Vec<String>> {
    let mut rows = Vec::new();
    let mut row = Vec::new();
    let mut field = String::new();
    let mut chars = input.chars().peekable();
    let mut quoted = false;
    let mut in_field = false;
    while let Some(c) = chars.next() {
        if quoted {
            if c == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    field.push('"');
                } else {
                    quoted = false;
                }
            } else {
                field.push(c);
            }
            continue;
        }
        if !in_field && c == '"' {
            quoted = true;
            in_field = true;
            continue;
        }
        if c == separator {
            row.push(std::mem::take(&mut field));
            in_field = false;
            continue;
        }
        if matches!(c, '\r' | '\n') {
            if c == '\r' && chars.peek() == Some(&'\n') {
                chars.next();
            }
            if in_field || !row.is_empty() {
                row.push(std::mem::take(&mut field));
            }
            rows.push(std::mem::take(&mut row));
            in_field = false;
            continue;
        }
        in_field = true;
        field.push(c);
    }
    if in_field || !row.is_empty() {
        row.push(field);
        rows.push(row);
    }
    rows
}

fn read_csv(path: &Path, suffix: &str) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|e| e.to_string())?;
    let input = String::from_utf8_lossy(&bytes);
    let output = rows_to_markdown(csv_records(
        &input,
        if suffix == ".tsv" { '\t' } else { ',' },
    ));
    Ok(if output.is_empty() {
        "(empty file)".into()
    } else {
        output
    })
}

fn cell_text(cell: &Data) -> String {
    match cell {
        Data::Empty => String::new(),
        Data::Bool(v) => if *v { "True" } else { "False" }.into(),
        Data::DateTime(value) => value
            .as_datetime()
            .map(|d| d.to_string())
            .unwrap_or_else(|| cell.to_string()),
        _ => cell.to_string(),
    }
}

fn read_excel(path: &Path) -> Result<String, String> {
    let mut workbook = open_workbook_auto(path).map_err(|e| e.to_string())?;
    let mut content = Vec::new();
    for name in workbook.sheet_names().to_owned() {
        let sheet = workbook.worksheet_range(&name).map_err(|e| e.to_string())?;
        let (first_row, first_col) = sheet.start().unwrap_or((0, 0));
        let empty_row = vec![String::new(); sheet.width().saturating_add(first_col as usize)];
        let rows =
            std::iter::repeat_n(empty_row, first_row as usize).chain(sheet.rows().map(|row| {
                std::iter::repeat_n(String::new(), first_col as usize)
                    .chain(row.iter().map(cell_text))
                    .collect::<Vec<_>>()
            }));
        let body = rows_to_markdown(rows);
        content.push(format!(
            "## Sheet: {name}\n\n{}",
            if body.is_empty() {
                "(empty sheet)"
            } else {
                &body
            }
        ));
    }
    Ok(content.join("\n\n"))
}

fn read_notebook(path: &Path) -> Result<String, String> {
    let raw = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let value: Value = serde_json::from_str(&raw).map_err(|e| {
        let detail = e.to_string();
        let kind = detail.split(" at line ").next().unwrap_or(&detail);
        if kind == "EOF while parsing an object" && raw.trim_end().ends_with('{') {
            let last = raw.rsplit('\n').next().unwrap_or_default();
            format!(
                "Expecting property name enclosed in double quotes: line {} column {} (char {})",
                raw.bytes().filter(|&b| b == b'\n').count() + 1,
                last.chars().count() + 1,
                raw.chars().count(),
            )
        } else {
            detail
        }
    })?;
    let cells = value
        .get("cells")
        .and_then(Value::as_array)
        .ok_or("Notebook cells must be a list")?;
    let mut blocks = Vec::new();
    for (i, cell) in cells.iter().enumerate() {
        let source = match cell.get("source") {
            Some(Value::String(s)) => s.clone(),
            Some(Value::Array(s)) => s
                .iter()
                .map(|v| v.as_str().ok_or("Notebook source must be text"))
                .collect::<Result<String, _>>()?,
            _ => return Err("Notebook source must be text".into()),
        };
        let mut lines = vec![format!("Cell {}:", i + 1)];
        lines.extend(splitlines(&source).into_iter().map(str::to_owned));
        blocks.push(lines.join("\n"));
    }
    Ok(blocks.join("\n\n"))
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Numbering {
    Always,
    Partial,
    None,
}

#[derive(Debug, PartialEq, Eq)]
pub struct LineSlice {
    pub body: String,
    pub start: usize,
    pub end: usize,
    pub total: usize,
    pub full_content: bool,
    pub clipped: bool,
}

impl LineSlice {
    fn line_count(&self) -> usize {
        // A direct read_path(..., limit=0) selects no lines. In that case
        // end is exactly one before start; subtracting first underflows.
        self.end.saturating_sub(self.start.saturating_sub(1))
    }
}

fn append_line(
    body: &mut String,
    remaining: &mut usize,
    line: &str,
    number: Option<usize>,
    newline: bool,
    first: bool,
) -> bool {
    use std::fmt::Write;
    let before = body.len();
    if newline {
        body.push('\n');
    }
    if let Some(number) = number.filter(|n| first || n.is_multiple_of(10)) {
        write!(body, "{number}: ").unwrap();
    }
    let prefix = body.len() - before;
    if prefix > *remaining {
        body.truncate(before + *remaining);
    } else {
        let available = *remaining - prefix;
        let count = line.chars().take(available.saturating_add(1)).count();
        if count <= available {
            body.push_str(line);
            *remaining = available - count;
            return true;
        }
        if first {
            body.extend(line.chars().take(available));
        }
    }
    if !first {
        body.truncate(before);
    }
    false
}

pub fn slice_lines<R: BufRead>(
    source: R,
    offset: usize,
    limit: usize,
    numbering: Numbering,
    universal_newlines: bool,
    max_chars: usize,
) -> Result<LineSlice, String> {
    slice_from(
        source,
        offset,
        limit,
        numbering,
        universal_newlines,
        max_chars,
        0,
    )
}

fn slice_from(
    source: impl BufRead,
    offset: usize,
    limit: usize,
    numbering: Numbering,
    universal_newlines: bool,
    max_chars: usize,
    mut total: usize,
) -> Result<LineSlice, String> {
    let mut end_limit = offset.saturating_add(limit);
    let mut remaining = max_chars;
    let mut clipped = false;
    let mut body = String::new();
    let preserve = numbering == Numbering::Partial && offset == 0;
    super::lines::visit_source_lines(source, preserve, |line| {
        total += 1;
        if total <= offset || total > end_limit {
            return true;
        }
        let normalized;
        let line =
            if preserve && universal_newlines && (line.ends_with('\r') || line.ends_with("\r\n")) {
                normalized = format!("{}\n", line.trim_end_matches(['\r', '\n']));
                &normalized
            } else {
                line
            };
        let first = total - 1 == offset;
        let number = (!preserve && numbering != Numbering::None).then_some(total);
        if !append_line(
            &mut body,
            &mut remaining,
            line,
            number,
            !preserve && !first,
            first,
        ) {
            clipped = first;
            end_limit = if first { total } else { total - 1 };
        }
        true
    })
    .map_err(|e| e.to_string())?;
    if total == 0 {
        return Ok(LineSlice {
            body: String::new(),
            start: 0,
            end: 0,
            total: 0,
            full_content: true,
            clipped: false,
        });
    }
    if offset >= total {
        return Err(format!(
            "Line offset {offset} is out of bounds for {total} lines"
        ));
    }
    let start = offset + 1;
    let mut end = end_limit.min(total);
    let full_content = offset == 0 && end == total && !clipped;
    if preserve && !full_content {
        let selected = std::mem::take(&mut body);
        remaining = max_chars;
        for (i, line) in split_keep_ends(&selected).take(end).enumerate() {
            if !append_line(
                &mut body,
                &mut remaining,
                line.trim_end_matches(is_eol),
                Some(i + 1),
                i > 0,
                i == 0,
            ) {
                clipped = i == 0;
                end = i.max(1);
                break;
            }
        }
    }
    Ok(LineSlice {
        body,
        start,
        end,
        total,
        full_content,
        clipped,
    })
}

fn read_extracted(path: &Path, suffix: &str) -> Result<String, String> {
    match suffix {
        ".csv" | ".tsv" => read_csv(path, suffix),
        ".ipynb" => read_notebook(path),
        ".xlsx" | ".xlsm" => read_excel(path),
        ".docx" => super::docx_tool::read_docx_compact(path),
        ".pptx" => super::pptx_tool::read_pptx_compact(path),
        _ => Err("Unknown extractor".into()),
    }
}

fn error(command: &str, output: impl Into<String>) -> ToolResult {
    ToolResult {
        name: "read".into(),
        status: "error".into(),
        output: output.into(),
        exit_code: 1,
        command: command.into(),
        ..Default::default()
    }
}

fn effect(path: &str, range: Option<(usize, usize)>) -> ResourceEffect {
    ResourceEffect {
        kind: "read".into(),
        resource: path.into(),
        start: range.map(|(a, _)| a as i64),
        end: range.map(|(_, b)| b as i64),
        metadata: json!({"resource_type":"filesystem"})
            .as_object()
            .unwrap()
            .clone(),
    }
}

fn range_result(
    path: &str,
    command: &str,
    prefix: String,
    mut output: String,
    range: &LineSlice,
) -> ToolResult {
    if range.clipped {
        output.push_str("\n[Line truncated. Increase max_chars to read the full line]");
    }
    let count = range.line_count();
    ToolResult {
        name: "read".into(),
        status: "ok".into(),
        output: format!("{prefix}, {output}"),
        model_output: Some(output),
        command: command.into(),
        full_content: range.full_content,
        result_kind: "file_content".into(),
        data: json!({"path":path,"line_count":count})
            .as_object()
            .unwrap()
            .clone(),
        effects: vec![effect(path, Some((range.start, range.end)))],
        ..Default::default()
    }
}

pub fn read_path(
    path: &Path,
    path_str: &str,
    offset: usize,
    limit: usize,
    command: &str,
    display_path: &str,
    max_chars: usize,
) -> ToolResult {
    let archive = path.ends_with("history.json")
        && path.parent().and_then(Path::parent).is_some_and(|root| {
            root.join(necli_infra::persistence::SESSION_DB_FILE)
                .is_file()
        });
    if !archive && !path.exists() {
        logger.debug(&format!("read: file not found path={path_str}"));
        let mut missing = error(command, format!("File not found: {}", path.display()));
        missing.model_output = Some("File not found".into());
        return missing;
    }
    if path.is_dir() {
        let entries = match fs::read_dir(path).and_then(|it| it.collect::<Result<Vec<_>, _>>()) {
            Ok(entries) => entries,
            Err(e) => return error(command, format!("Read error: {e}")),
        };
        let mut entries = entries.into_iter().map(|e| e.path()).collect::<Vec<_>>();
        entries.sort();
        let names = entries
            .into_iter()
            .filter_map(|entry| {
                let target = checked_path(&entry).ok()?;
                let name = entry.file_name()?.to_string_lossy();
                Some(if target.is_dir() {
                    format!("{name}/")
                } else {
                    name.into_owned()
                })
            })
            .collect::<Vec<_>>()
            .join("\n");
        let range = match slice_lines(
            Cursor::new(names),
            offset,
            limit,
            Numbering::Partial,
            false,
            max_chars,
        ) {
            Ok(range) => range,
            Err(e) => return error(command, format!("Read error: {e}")),
        };
        let output = if range.total == 0 {
            "0 elements:".to_owned()
        } else if range.full_content {
            format!("{} elements:\n{}", range.total, range.body)
        } else {
            format!(
                "elements {}-{} of {}:\n{}",
                range.start, range.end, range.total, range.body
            )
        };
        return range_result(
            path_str,
            command,
            format!("Read directory {path_str}"),
            output,
            &range,
        );
    }

    let name = path.file_name().unwrap_or_default().to_string_lossy();
    let suffix = path
        .extension()
        .map(|e| format!(".{}", e.to_string_lossy().to_lowercase()))
        .unwrap_or_default();
    if IMAGE_SUFFIXES.contains(&suffix.as_str()) {
        return ToolResult {
            name: "read".into(),
            status: "ok".into(),
            output: format!("[image: {path_str} · {suffix} — will be sent as image]"),
            model_output: Some("Image attached".into()),
            command: command.into(),
            image_path: Some(path.into()),
            full_content: true,
            result_kind: "file_content".into(),
            data: json!({"path":path_str}).as_object().unwrap().clone(),
            effects: vec![effect(path_str, None)],
            ..Default::default()
        };
    }

    if (!suffix.is_empty() || name.starts_with('.'))
        && !EXTRACTORS.contains(&suffix.as_str())
        && !TEXT_SUFFIXES.contains(&suffix.as_str())
        && !TEXT_FILENAMES.contains(&name.to_lowercase().as_str())
    {
        let mut message = format!(
            "Unknown file format: {}",
            if suffix.is_empty() {
                name.as_ref()
            } else {
                &suffix
            }
        );
        if matches!(suffix.as_str(), ".xls" | ".xlsb") {
            message.push_str(&format!(
                ". Excel format {suffix} is not supported. To convert the file, use .xlsx"
            ));
        }
        let mut supported = EXTRACTORS
            .iter()
            .chain(IMAGE_SUFFIXES)
            .chain(TEXT_SUFFIXES)
            .copied()
            .collect::<Vec<_>>();
        supported.sort_unstable();
        return error(command,format!("{message}\nSupported file formats: {}\nAlso supported: directories, non-hidden files without an extension, and {}",supported.join(", "),TEXT_FILENAMES.join(", ")));
    }

    let mut file_format = if suffix.is_empty() {
        "text"
    } else {
        &suffix[1..]
    };
    let mut more_pdf_pages = false;
    let selection = (|| {
        if archive {
            let parent = path.parent().unwrap();
            let root = parent.parent().ok_or("Missing session root")?;
            let session_id = parent
                .file_name()
                .and_then(|s| s.to_str())
                .ok_or("Missing session id")?;
            let value = crate::infrastructure::persistence::sessions::read_history(parent)?;
            let value = SessionPayloads::new(root).materialize(session_id, &value)?;
            let encoded = serde_json::to_string_pretty(&value).map_err(|e| e.to_string())?;
            slice_lines(
                Cursor::new(encoded),
                offset,
                limit,
                Numbering::Partial,
                false,
                max_chars,
            )
        } else if EXTRACTORS.contains(&suffix.as_str()) {
            if matches!(suffix.as_str(), ".xlsx" | ".xlsm") {
                file_format = "excel";
            }
            let (content, skipped) = if suffix == ".pdf" {
                let window = pdf::layout::read_window(path, offset, limit, max_chars)?;
                more_pdf_pages = window.more;
                (window.text, window.skipped)
            } else {
                (read_extracted(path, &suffix)?, 0)
            };
            let numbering = if suffix == ".ipynb" {
                Numbering::None
            } else {
                Numbering::Always
            };
            slice_from(
                Cursor::new(content),
                offset,
                limit,
                numbering,
                false,
                max_chars,
                skipped,
            )
        } else {
            let file = File::open(path).map_err(|e| e.to_string())?;
            slice_lines(
                BufReader::new(file),
                offset,
                limit,
                Numbering::Always,
                true,
                max_chars,
            )
        }
    })();
    let range = match selection {
        Ok(range) => range,
        Err(e) => return error(command, format!("Error reading {file_format}: {e}")),
    };
    let output = if more_pdf_pages {
        format!(
            "lines {}-{} (more PDF pages):\n{}",
            range.start, range.end, range.body
        )
    } else if range.total == 0 {
        "0 lines:".to_owned()
    } else if range.full_content {
        format!("lines {}-{}:\n{}", range.start, range.end, range.body)
    } else {
        format!(
            "{} lines of {}:\n{}",
            range.line_count(),
            range.total,
            range.body
        )
    };
    range_result(
        path_str,
        command,
        format!("Read file {display_path}"),
        output,
        &range,
    )
}

pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    let path = call.args.get("path").map(value_text).unwrap_or_default();
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Reads filesystem content".into()],
        },
        operation: "read".into(),
        resources: vec![path.clone()],
        parameters: json!({"path":path}).as_object().unwrap().clone(),
        ..Default::default()
    }
}

pub fn read(call: &ToolCall) -> Result<ToolResult, String> {
    let path_str = call
        .args
        .get("path")
        .and_then(Value::as_str)
        .ok_or("path must be a string")?;
    let path = resolve_path(path_str, None).map_err(|e| e.to_string())?;
    let offset = call.args.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let limit = call
        .args
        .get("limit")
        .and_then(Value::as_u64)
        .unwrap_or(1000)
        .max(1) as usize;
    let result = read_path(
        &path,
        path_str,
        offset,
        limit,
        &call.command,
        &path.to_string_lossy(),
        call.args
            .get("max_chars")
            .and_then(Value::as_u64)
            .map_or(DEFAULT_MAX_CHARS, |n| n as usize),
    );
    super::terminal_file::note_completed_file(call, &result, &path);
    Ok(result)
}

pub static TOOL: LazyLock<RegisteredTool> = LazyLock::new(|| {
    RegisteredTool::new(ToolDescriptor{
    name:"read".into(),description:"Read directories and supported files, including source code, images, DOCX, PPTX, Jupyter notebooks (.ipynb), CSV, TSV, .xlsx/.xlsm Excel workbooks, and PDF. Unknown formats return an error listing supported formats".into(),
    input_schema:json!({"type":"object","properties":{
        "path":{"type":"string","description":"Absolute or working-directory-relative file or directory path"},
        "limit":{"type":"integer","minimum":1,"description":"Maximum lines to read","default":1000},
        "max_chars":{"type":"integer","minimum":1,"description":"Maximum characters in the returned content, including line numbers and newlines","default":DEFAULT_MAX_CHARS},
        "offset":{"type":"integer","minimum":0,"description":"Number of lines to skip. Prefixes use 1-based line numbers on the first returned line and multiples of 10","default":0}
    },"required":["path"],"additionalProperties":false}).as_object().unwrap().clone(),
    policy:ToolPolicy{allowed_modes:[AgentMode::Agent,AgentMode::Planning,AgentMode::Swarm].into_iter().collect(),
        scheduling:"parallel_safe".into(),stream_phase:"inline".into(),read_only:true,
        allowed_roles:["implement","scout","verify","merge"].into_iter().map(str::to_owned).collect(),..Default::default()},
    category:"files".into(),result_kind:"file_content".into(),nonblank_arguments:vec!["path".into()],..Default::default()
},ToolHandler::sync(read),assess_permission)
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn zero_limit_direct_read_preserves_an_empty_interval() {
        let tmp = tempfile::tempdir().unwrap();
        let file = tmp.path().join("rows.txt");
        std::fs::write(&file, "first\nsecond\n").unwrap();
        for offset in [0, 1] {
            let result = read_path(
                &file,
                "rows.txt",
                offset,
                0,
                "read",
                "rows.txt",
                DEFAULT_MAX_CHARS,
            );
            assert_eq!(result.status, "ok");
            assert_eq!(result.output, "Read file rows.txt, 0 lines of 2:\n");
            assert_eq!(result.data["line_count"], 0);
        }
    }

    #[test]
    fn clipped_source_lines_use_universal_newlines() {
        let r = slice_lines(
            Cursor::new("one\r\ntwo\u{2028}\rthree"),
            1,
            2,
            Numbering::Always,
            true,
            DEFAULT_MAX_CHARS,
        )
        .unwrap();
        assert_eq!(
            r,
            LineSlice {
                body: "2: two\n".into(),
                start: 2,
                end: 3,
                total: 4,
                full_content: false,
                clipped: false
            }
        );
    }
    #[test]
    fn quoted_rows_and_notebook_newline_preservation() {
        assert_eq!(
            rows_to_markdown(csv_records(
                "left,right\r\n\"cell, one\",\"cell\n two\"\n",
                ','
            )),
            "| left | right |\n| --- | --- |\n| cell, one | cell\n two |"
        );
    }
}
