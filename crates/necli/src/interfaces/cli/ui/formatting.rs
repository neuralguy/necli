use super::{
    configuration::{legacy_read::current_ui_settings, settings::UIConfig},
    constants::{BAR_EMPTY_END, BAR_EMPTY_START, BAR_FILLED_END, BAR_FILLED_START},
};
use fancy_regex::Regex;
use std::sync::LazyLock;

type FragmentConverter<'a> = dyn Fn(&str) -> Result<String, String> + 'a;

static CODE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?ms)^ {0,3}(?P<fence>`{3,}(?!`)(?![^\n]*`)|~{3,})(?P<label>[^\n]*)\n(?P<body>.*?)",
        r"(?:^ {0,3}(?P<close>(?P=fence))(?:(?<=`)`*|(?<=~)~*)[ \t]*$|\z)",
        r"|(?<!`)(?P<span>`+)(?!`).+?(?<!`)(?P=span)(?!`)",
    ))
    .expect("literal code delimiters")
});
static MATH: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?s)(?<!\\)(?P<escapes>(?:\\\\)*)(?:",
        r"\$\$(?P<display>(?:\\.|(?!\$\$)[^\\])+?)\$\$",
        r"|\\\[(?P<bracket>(?:(?!\\\])\\.|[^\\])+?)\\\]",
        r"|\\\((?P<paren>(?:(?!\\\))\\.|[^\\])+?)\\\)",
        r"|(?<!\$)\$(?![\s$])(?P<inline>(?:\\[^\n]|[^$\\\n])+?)(?<!\s)\$(?![\d$]))",
    ))
    .expect("literal math delimiters")
});
// '_' is itself a Unicode word character. A non-boundary on both sides
// is equivalent to two word-character lookarounds, without backtracking.
static IDENTIFIER: LazyLock<regex::Regex> =
    LazyLock::new(|| regex::Regex::new(r"\B_\B").expect("literal identifier pattern"));
static TILDES: LazyLock<regex::Regex> =
    LazyLock::new(|| regex::Regex::new(r"(?m)^ {0,3}(~+)[ \t]*$").unwrap());
static BACKTICKS: LazyLock<regex::Regex> = LazyLock::new(|| regex::Regex::new(r"`+").unwrap());

/// Match a complete opening line, excluding its newline. The same rules
/// drive incremental block detection and the literal-block fast path.
pub(super) fn code_fence(line: &str) -> Option<(&str, &str)> {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return None;
    }
    let marker = match trimmed.as_bytes().first()? {
        b'`' => '`',
        b'~' => '~',
        _ => return None,
    };
    let info = trimmed.trim_start_matches(marker);
    let n = trimmed.len() - info.len();
    if n < 3 || (marker == '`' && info.contains('`')) {
        return None;
    }
    Some((&trimmed[..n], info))
}

/// A streamed block is usually a single (possibly unfinished) fence.
/// Don't run two backtracking, whole-document searches over its body.
/// Fall back to the mixed Markdown parser as soon as the fence ends early.
fn literal_code_block(text: &str) -> bool {
    let Some((head, body)) = text.split_once('\n') else {
        return false;
    };
    let Some((marker, info)) = code_fence(head) else {
        return false;
    };
    if info.trim().eq_ignore_ascii_case("math") {
        return false;
    }
    let delimiter = marker.as_bytes()[0] as char;
    let mut lines = body.split('\n');
    while let Some(line) = lines.next() {
        let trimmed = line.trim_start_matches(' ');
        if line.len() - trimmed.len() <= 3
            && trimmed.starts_with(marker)
            && trimmed
                .trim_start_matches(delimiter)
                .trim_matches([' ', '\t'])
                .is_empty()
        {
            return lines.all(|s| s.trim().is_empty());
        }
    }
    true
}

fn convert(
    fragment: &str,
    block: bool,
    markdown: bool,
    converter: Option<&FragmentConverter<'_>>,
) -> Result<String, String> {
    let value = converter.ok_or("LaTeX rendering requires a fragment converter")?(fragment.trim())?;
    if !markdown {
        return Ok(value);
    }
    if block || value.contains('\n') {
        let longest = TILDES
            .captures_iter(&value)
            .map(|cap| cap[1].len())
            .max()
            .unwrap_or_default();
        let fence = "~".repeat((longest + 1).max(3));
        return Ok(format!("\n\n{fence}text\n{value}\n{fence}\n\n"));
    }
    if value.contains(['*', '_', '\\', '`', '[', ']', '~', '|']) {
        let n = BACKTICKS
            .find_iter(&value)
            .map(|m| m.len())
            .max()
            .unwrap_or_default()
            + 1;
        let delimiter = "`".repeat(n);
        let pad = if value.starts_with('`') || value.ends_with('`') {
            " "
        } else {
            ""
        };
        Ok(format!("{delimiter}{pad}{value}{pad}{delimiter}"))
    } else {
        Ok(value)
    }
}
fn convert_math(
    text: &str,
    markdown: bool,
    converter: Option<&FragmentConverter<'_>>,
) -> Result<String, String> {
    let mut result = String::new();
    let mut start = 0;
    for cap in MATH.captures_iter(text) {
        let cap = cap.map_err(|e| e.to_string())?;
        let matched = cap.get(0).expect("match body");
        result.push_str(&text[start..matched.start()]);
        result.push_str(cap.name("escapes").expect("escape capture").as_str());
        if let Some(fragment) = ["display", "bracket", "paren", "inline"]
            .into_iter()
            .find_map(|name| cap.name(name))
        {
            result.push_str(&convert(fragment.as_str(), false, markdown, converter)?);
        }
        start = matched.end();
    }
    result.push_str(&text[start..]);
    Ok(result)
}

pub fn latex_to_unicode(
    text: &str,
    converter: Option<&FragmentConverter<'_>>,
    markdown: bool,
) -> Result<String, String> {
    if !["$", r"\(", r"\[", "```", "~~~"]
        .iter()
        .any(|marker| text.contains(marker))
        || literal_code_block(text)
    {
        return Ok(text.into());
    }
    let mut result = String::new();
    let mut start = 0;
    for code in CODE.captures_iter(text) {
        let code = code.map_err(|e| e.to_string())?;
        let matched = code.get(0).expect("match body");
        result.push_str(&convert_math(
            &text[start..matched.start()],
            markdown,
            converter,
        )?);
        if code.name("close").is_some()
            && code
                .name("label")
                .is_some_and(|label| label.as_str().trim().eq_ignore_ascii_case("math"))
        {
            result.push_str(&convert(
                code.name("body").expect("fenced code body").as_str(),
                true,
                markdown,
                converter,
            )?);
        } else {
            result.push_str(matched.as_str());
        }
        start = matched.end();
    }
    result.push_str(&convert_math(&text[start..], markdown, converter)?);
    Ok(result)
}

pub fn escape_md_underscores(text: &str) -> String {
    if !text.contains('_') || literal_code_block(text) {
        return text.into();
    }
    if !text.contains('`') && !text.contains("~~~") {
        return IDENTIFIER.replace_all(text, r"\_").into_owned();
    }
    let mut result = String::with_capacity(text.len());
    let mut start = 0;
    for code in CODE.find_iter(text) {
        let Ok(code) = code else {
            // If a mixed document exceeds the fence parser's limit, keep
            // unclassified text literal instead of modifying source code.
            result.push_str(&text[start..]);
            return result;
        };
        result.push_str(&IDENTIFIER.replace_all(&text[start..code.start()], r"\_"));
        result.push_str(code.as_str());
        start = code.end();
    }
    result.push_str(&IDENTIFIER.replace_all(&text[start..], r"\_"));
    result
}

pub fn format_size(size: i64) -> String {
    if size < 1024 {
        format!("{size}B")
    } else if size < 1024 * 1024 {
        format!("{:.1}K", size as f64 / 1024.0)
    } else if size < 1024 * 1024 * 1024 {
        format!("{:.1}M", size as f64 / (1024.0 * 1024.0))
    } else {
        format!("{:.1}G", size as f64 / (1024.0 * 1024.0 * 1024.0))
    }
}

pub fn format_tokens(tokens: i64) -> String {
    if tokens < 1000 {
        tokens.to_string()
    } else if tokens < 1_000_000 {
        format!("{:.1}K", tokens as f64 / 1000.0)
    } else {
        format!("{:.2}M", tokens as f64 / 1_000_000.0)
    }
}

pub fn progress_bar(current: i64, total: i64, width: Option<usize>) -> Result<String, String> {
    let settings = current_ui_settings();
    let ui = UIConfig::new(settings.as_ref());
    let width = width.unwrap_or_else(|| {
        ui.get("limits.progress_bar_width", 10.into())
            .as_u64()
            .unwrap_or(10) as usize
    });
    let ratio = if total <= 0 {
        0.0
    } else {
        (current as f64 / total as f64).clamp(0.0, 1.0)
    };
    let reached =
        [0.0, 0.05, 0.10, 0.15, 0.30, 0.50, 0.65, 0.80, 0.90, 1.0].partition_point(|x| *x <= ratio);
    let filled = width.saturating_mul(reached) / 10;
    let empty = width - filled;
    let mut blend = if width > 0 {
        2.0 * filled as f64 / width as f64
    } else {
        0.0
    };
    let (a, b) = if blend <= 1.0 {
        ("success", "warning")
    } else {
        blend -= 1.0;
        ("warning", "error")
    };
    let color = |role: &str| {
        let raw = ui.get(&format!("colors.{role}"), "".into());
        raw.as_str()
            .unwrap_or_default()
            .parse::<svgtypes::Color>()
            .map_err(|e| e.to_string())
    };
    let (start, end) = (color(a)?, color(b)?);
    let mix = |x: u8, y: u8| (x as f64 + (y as f64 - x as f64) * blend).round_ties_even() as u8;
    let mut filled_str = ui
        .get("symbols.progress_filled", "█".into())
        .as_str()
        .unwrap_or("█")
        .repeat(filled);
    if filled > 0 {
        filled_str = format!(
            "\x1b[38;2;{};{};{}m{filled_str}\x1b[0m",
            mix(start.red, end.red),
            mix(start.green, end.green),
            mix(start.blue, end.blue)
        );
    }
    let empty_str = ui
        .get("symbols.progress_empty", "░".into())
        .as_str()
        .unwrap_or("░")
        .repeat(empty);
    Ok(format!(
        "{BAR_FILLED_START}{filled_str}{BAR_FILLED_END}{BAR_EMPTY_START}{empty_str}{BAR_EMPTY_END}"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn large_literal_blocks_and_unicode_identifiers_preserve_source() {
        let payload = "x".repeat(1 << 20);
        let source = format!("```rust\n{payload}\na_b\n```");
        assert!(latex_to_unicode(&source, None, true).unwrap() == source);
        assert!(escape_md_underscores(&source) == source);
        assert!(escape_md_underscores(&format!("{payload}a_b")) == format!(r"{payload}a\_b"));
        assert_eq!(
            escape_md_underscores("имя_файла _x x_ a__b A_界 a_🎨 `x_y`"),
            r"имя\_файла _x x_ a\_\_b A\_界 a_🎨 `x_y`"
        );
    }

    #[test]
    fn streamed_fences_skip_math_and_identifier_processing_only_inside_code() {
        let convert = |text: &str| Ok(format!("[{text}]"));
        for text in [
            "```rust\nlet a_b = \"$x$\";\n```",
            "  ~~~~sh\n$x$\n~~~\na_b\n ~~~~~\t\n",
            "````\n```\n$x$\n`a_b`",
            "~~~\n$x$\n    ~~~\na_b",
        ] {
            assert!(literal_code_block(text));
            assert_eq!(latex_to_unicode(text, None, true).unwrap(), text);
            assert_eq!(escape_md_underscores(text), text);
        }
        let mixed = "```rs\na_b\n````\n\n$x$ a_b";
        assert_eq!(
            latex_to_unicode(mixed, Some(&convert), false).unwrap(),
            "```rs\na_b\n````\n\n[x] a_b"
        );
        assert_eq!(
            escape_md_underscores(mixed),
            "```rs\na_b\n````\n\n$x$ a\\_b"
        );
        assert_eq!(
            latex_to_unicode("~~~MaTh\nx\n~~~", Some(&convert), false).unwrap(),
            "[x]"
        );
        assert!(code_fence("```a`b").is_none());
        assert!(code_fence("    ~~~").is_none());
    }

    #[test]
    fn inline_math_and_code_source_stay_distinct() {
        let convert = |text: &str| Ok(format!("[{text}]"));
        assert_eq!(
            latex_to_unicode("text `$x$` then $x$", Some(&convert), false).unwrap(),
            "text `$x$` then [x]"
        );
        assert_eq!(
            escape_md_underscores("file_name `a_b`"),
            r"file\_name `a_b`"
        );
    }
}
