use chrono::{DateTime, NaiveDate, NaiveDateTime, Utc};
use regex::{Captures, Regex};

use crate::edit::Editor;
use crate::xml::escape_text;

fn normalized_timestamp(value: Option<&str>) -> Result<String, String> {
    let timestamp = match value {
        Some(value) => {
            let input = value.trim();
            if let Ok(parsed) = DateTime::parse_from_rfc3339(input) {
                parsed.with_timezone(&Utc)
            } else if let Ok(parsed) = NaiveDateTime::parse_from_str(input, "%Y-%m-%dT%H:%M:%S%.f")
                .or_else(|_| NaiveDateTime::parse_from_str(input, "%Y-%m-%d %H:%M:%S%.f"))
            {
                parsed.and_utc()
            } else if let Ok(date) = NaiveDate::parse_from_str(input, "%Y-%m-%d") {
                date.and_hms_opt(0, 0, 0)
                    .ok_or("invalid savedAt date")?
                    .and_utc()
            } else {
                return Err("savedAt must be a valid ISO-8601 timestamp".to_string());
            }
        }
        None => Utc::now(),
    };

    Ok(timestamp.format("%Y-%m-%dT%H:%M:%SZ").to_string())
}

pub fn patch_core_xml(xml: &str, timestamp: Option<&str>) -> Result<String, String> {
    let timestamp = escape_text(&normalized_timestamp(timestamp)?);
    let modified = Regex::new(r"(?s)(<dcterms:modified[^>]*>).*?(</dcterms:modified>)")
        .map_err(|e| e.to_string())?;
    let revision =
        Regex::new(r"(<cp:revision>)(\d+)(</cp:revision>)").map_err(|e| e.to_string())?;

    let xml = modified.replace_all(xml, |capt: &Captures<'_>| {
        format!("{}{}{}", &capt[1], timestamp, &capt[2])
    });

    Ok(revision
        .replace_all(&xml, |capt: &Captures<'_>| {
            let value = capt[2].parse::<u64>();

            if let Ok(value) = value {
                if let Some(next) = value.checked_add(1) {
                    return format!("{}{}{}", &capt[1], next, &capt[3]);
                }
            }

            capt[0].to_string()
        })
        .to_string())
}

pub fn update_core(editor: &mut Editor, timestamp: Option<&str>) -> Result<(), String> {
    let path = "docProps/necli.core.xml";

    if let Some(original) = editor.archive.optional_xml(path) {
        let patched = patch_core_xml(&original, timestamp)?;

        if patched != original {
            editor.archive.set_xml(path, patched);
        }
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_revision_increments_and_timestamp_normalizes() {
        let xml = "<cp:coreProperties><cp:revision>7</cp:revision><dcterms:modified>old</dcterms:modified></cp:coreProperties>";
        let changed = patch_core_xml(xml, Some("2026-10-17T14:35:00+02:00")).unwrap();
        assert!(changed.contains("<cp:revision>8</cp:revision>"));
        assert!(changed.contains("2026-10-17T12:35:00Z"));
    }

    #[test]
    fn invalid_timestamp_is_rejected() {
        assert!(normalized_timestamp(Some("last friday")).is_err());
    }
}
