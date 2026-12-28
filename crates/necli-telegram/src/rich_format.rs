use super::view_helpers::escape_html;
use crate::interfaces::shared::formatting::trim_whitespace;
use html_escape::decode_html_entities;
use indexmap::IndexMap;
use pulldown_cmark::{CodeBlockKind, Event, Options, Parser, Tag, TagEnd};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    borrow::Cow,
    collections::BTreeSet,
    ops::{Add, Range},
    sync::LazyLock,
};
use url::Url;

pub const RICH_TEXT_LIMIT: usize = 32_768;
pub const RICH_BLOCK_LIMIT: usize = 500;
pub const RICH_DEPTH_LIMIT: usize = 16;
pub const RICH_MEDIA_LIMIT: usize = 50;
pub const RICH_TABLE_COLUMNS: usize = 20;

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Answer {
    pub text: String,
    #[serde(default)]
    pub cancelled: bool,
}
impl Answer {
    pub fn from_model(text: &str, cancelled: bool) -> Option<Self> {
        let visible = without_infographics(text);
        let mut text = trim_whitespace(&visible);
        if cancelled && text == "[Interrupted]" {
            text = ""
        }
        (!text.is_empty() || cancelled).then(|| Self {
            text: text.into(),
            cancelled,
        })
    }
}
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Size {
    pub text: usize,
    pub blocks: usize,
    pub depth: usize,
    pub media: usize,
    pub columns: usize,
}
impl Add for Size {
    type Output = Self;
    fn add(self, other: Self) -> Self {
        Self {
            text: self.text + other.text,
            blocks: self.blocks + other.blocks,
            depth: self.depth.max(other.depth),
            media: self.media + other.media,
            columns: self.columns.max(other.columns),
        }
    }
}
impl Size {
    pub fn fits(self) -> bool {
        self.text <= RICH_TEXT_LIMIT
            && self.blocks <= RICH_BLOCK_LIMIT
            && self.depth <= RICH_DEPTH_LIMIT
            && self.media <= RICH_MEDIA_LIMIT
            && self.columns <= RICH_TABLE_COLUMNS
    }
    fn literal(source: &str) -> Self {
        Self {
            text: source.len(),
            blocks: 1,
            depth: 1,
            ..Default::default()
        }
    }
}
pub fn _url_allowed(value: &str, media: bool) -> bool {
    if value.starts_with('#') {
        return !media;
    }
    let Ok(url) = Url::parse(value) else {
        return false;
    };
    let authority = value
        .split_once("://")
        .map(|(_, rest)| rest.split(['/', '?', '#']).next().unwrap_or_default())
        .unwrap_or_default();
    match url.scheme() {
        "http" | "https" => {
            !authority.is_empty()
                && !authority.contains('@')
                && url.host_str().is_some_and(|s| !s.is_empty())
                && url.username().is_empty()
                && url.password().is_none()
        }
        "tg" if media => matches!(authority, "emoji" | "time"),
        "tg" => authority == "user",
        "mailto" | "tel" => !media,
        _ => false,
    }
}
fn attrs(tag: &str) -> Option<&'static [&'static str]> {
    Some(match tag {
        "a" => &["href", "name"],
        "code" => &["class"],
        "tg-reference" => &["name"],
        "tg-emoji" => &["emoji-id"],
        "tg-time" => &["unix", "format"],
        "ol" => &["start", "type", "reversed"],
        "li" => &["value", "type"],
        "input" => &["type", "checked"],
        "blockquote" => &["expandable"],
        "details" => &["open"],
        "img" => &["src", "alt", "tg-spoiler"],
        "video" => &["src", "tg-spoiler"],
        "audio" | "tg-document" => &["src"],
        "tg-map" => &["lat", "long", "zoom", "width", "height"],
        "table" => &["bordered", "striped", "compact"],
        "td" | "th" => &["align", "valign", "colspan", "rowspan"],
        "b" | "strong" | "i" | "em" | "u" | "ins" | "s" | "strike" | "del" | "pre" | "mark"
        | "sub" | "sup" | "tg-spoiler" | "tg-math" | "tg-math-block" | "p" | "br" | "hr"
        | "footer" | "ul" | "cite" | "aside" | "summary" | "figure" | "figcaption"
        | "tg-collage" | "tg-slideshow" | "thead" | "tbody" | "tfoot" | "caption" | "tr" | "h1"
        | "h2" | "h3" | "h4" | "h5" | "h6" => &[],
        _ => return None,
    })
}
fn html_block(tag: &str) -> bool {
    matches!(
        tag,
        "p" | "pre"
            | "hr"
            | "footer"
            | "ul"
            | "ol"
            | "li"
            | "blockquote"
            | "aside"
            | "details"
            | "figure"
            | "table"
            | "tr"
            | "tg-math-block"
            | "tg-map"
            | "tg-collage"
            | "tg-slideshow"
            | "img"
            | "video"
            | "audio"
            | "tg-document"
            | "h1"
            | "h2"
            | "h3"
            | "h4"
            | "h5"
            | "h6"
    )
}
fn media(tag: &str) -> bool {
    matches!(tag, "img" | "video" | "audio" | "tg-document")
}
fn attr_escape(value: &str) -> String {
    escape_html(value)
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

#[derive(Default)]
pub struct RichHtml {
    pub parts: String,
    pub size: Size,
    pub stack: Vec<String>,
    rows: Vec<usize>,
    pub complete: bool,
}
impl RichHtml {
    fn data(&mut self, text: &str) {
        self.parts.push_str(&escape_html(text));
        self.size.text += text.len();
    }
    fn start(&mut self, source: &str, tag: &str, attributes: &str) {
        static ATTRIBUTE: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r#"(?s)([^\s"'=<>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?"#)
                .unwrap()
        });
        let Some(allowed) = attrs(tag) else {
            self.data(source);
            return;
        };
        let mut clean = IndexMap::<String, Option<String>>::new();
        for found in ATTRIBUTE.captures_iter(attributes) {
            let key = found[1].to_lowercase();
            if !allowed.contains(&key.as_str()) {
                continue;
            }
            let value = (2..=4)
                .find_map(|i| found.get(i))
                .map(|m| decode_html_entities(m.as_str()).into_owned());
            if matches!(key.as_str(), "src" | "href")
                && !value
                    .as_ref()
                    .is_some_and(|s| _url_allowed(s, key == "src"))
            {
                continue;
            }
            if tag == "input" && key == "type" && value.as_deref() != Some("checkbox") {
                continue;
            }
            clean.insert(key, value);
        }
        if (media(tag) && !clean.contains_key("src"))
            || (tag == "input" && !clean.contains_key("type"))
        {
            self.data(source);
            return;
        }
        self.parts.push('<');
        self.parts.push_str(tag);
        for (key, value) in &clean {
            self.parts.push(' ');
            self.parts.push_str(key);
            if let Some(value) = value {
                self.parts.push_str("=\"");
                self.parts.push_str(&attr_escape(value));
                self.parts.push('"');
            }
        }
        self.parts.push('>');
        let attr = |key: &str| {
            clean
                .get(key)
                .and_then(Option::as_deref)
                .unwrap_or_default()
        };
        if html_block(tag) {
            self.size.blocks += 1
        }
        if media(tag) && !attr("src").starts_with("tg://") {
            self.size.media += 1
        }
        if tag == "img" {
            self.size.text += attr("alt").len();
        }
        if tag == "tr" {
            self.rows.push(0)
        }
        if matches!(tag, "td" | "th") {
            if let Some(row) = self.rows.last_mut() {
                let span = attr("colspan");
                *row += if !span.is_empty() && span.bytes().all(|b| b.is_ascii_digit()) {
                    span[..span.len().min(3)].parse::<usize>().unwrap_or(1)
                } else {
                    1
                };
                self.size.columns = self.size.columns.max(*row);
            }
        }
        if !matches!(tag, "br" | "hr" | "img" | "input" | "tg-map") {
            self.stack.push(tag.into());
            self.size.depth = self.size.depth.max(self.stack.len());
        }
    }
    fn end(&mut self, tag: &str) {
        if !self.stack.iter().any(|open| open == tag) {
            self.data(&format!("</{tag}>"));
            return;
        }
        while let Some(open) = self.stack.pop() {
            self.parts.push_str(&format!("</{open}>"));
            if open == "tr" {
                self.rows.pop();
            }
            if open == tag {
                break;
            }
        }
    }
    pub fn feed(&mut self, mut html: &str) {
        while !html.is_empty() {
            let Some(left) = html.find('<') else {
                self.data(&decode_html_entities(html));
                break;
            };
            self.data(&decode_html_entities(&html[..left]));
            html = &html[left..];
            // A comparison sign ("1 < 4") is text. Consuming through the
            // next '>' here would swallow a following closing tag.
            if !html
                .as_bytes()
                .get(1)
                .is_some_and(|c| c.is_ascii_alphabetic() || matches!(c, b'/' | b'!' | b'?'))
            {
                self.data("<");
                html = &html[1..];
                continue;
            }
            if html.starts_with("<!--") {
                if let Some(end) = html.find("-->") {
                    html = &html[end + 3..];
                    continue;
                }
            }
            let mut quote = None;
            let right = html.char_indices().find_map(|(i, c)| {
                if let Some(q) = quote {
                    if c == q {
                        quote = None;
                    }
                } else if matches!(c, '\'' | '"') {
                    quote = Some(c);
                } else if c == '>' {
                    return Some(i);
                }
                None
            });
            let Some(right) = right else {
                self.data(html);
                break;
            };
            let source = &html[..=right];
            let inside = html[1..right].trim_end();
            html = &html[right + 1..];
            if inside.starts_with(['!', '?']) {
                continue;
            }
            if let Some(end) = inside.strip_prefix('/') {
                self.end(&end.trim().to_ascii_lowercase());
                continue;
            }
            let single = inside.ends_with('/');
            let inner = inside.strip_suffix('/').unwrap_or(inside);
            let name = inner.split_whitespace().next().unwrap_or_default();
            if name.is_empty() || !inner.starts_with(name) {
                self.data(source);
                continue;
            }
            let tag = name.to_ascii_lowercase();
            let depth = self.stack.len();
            self.start(source, &tag, &inner[name.len()..]);
            if single && self.stack.len() > depth {
                self.end(&tag)
            }
        }
    }
    pub fn finish(&mut self) -> String {
        self.complete = self.stack.is_empty();
        while let Some(tag) = self.stack.last().cloned() {
            self.end(&tag);
        }
        std::mem::take(&mut self.parts)
    }
}
fn parse(source: &str) -> impl Iterator<Item = (Event<'_>, Range<usize>)> {
    Parser::new_ext(
        source,
        Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH,
    )
    .into_offset_iter()
}
pub(super) fn without_infographics(source: &str) -> Cow<'_, str> {
    if !source.contains("necli-ui") {
        return Cow::Borrowed(source);
    }

    let mut sections = Vec::new();
    let mut cursor = 0;
    let mut depth = 0usize;
    for (event, range) in parse(source) {
        match event {
            Event::Start(tag) => {
                if depth == 0
                    && matches!(tag, Tag::CodeBlock(CodeBlockKind::Fenced(info)) if info.trim() == "necli-ui")
                {
                    let start = source[..range.start].rfind('\n').map_or(0, |i| i + 1);
                    let before = source[cursor..start].trim_end_matches(['\r', '\n']);
                    if !before.is_empty() {
                        sections.push(before);
                    }
                    let tail = source[range.end..].trim_start_matches(['\r', '\n']);
                    cursor = source.len() - tail.len();
                }
                depth += 1;
            }
            Event::End(_) => depth -= 1,
            _ => (),
        }
    }
    if cursor == 0 {
        return Cow::Borrowed(source);
    }
    if cursor < source.len() {
        sections.push(&source[cursor..]);
    }
    Cow::Owned(sections.join("\n\n"))
}

fn _escape_action_tags(source: &str) -> String {
    static ACTION: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)<(/?tg-(?:button(?:-row)?|thinking)\b)").unwrap());
    ACTION.replace_all(source, "&lt;$1").into_owned()
}
fn _safe_markdown(source: &str, draft: bool) -> (String, Size) {
    let mut html = RichHtml::default();
    let mut scan = 0;
    let mut parts = String::new();
    let mut depth = 0usize;
    let mut columns = 0;
    let mut code = false;
    let mut normalized_html = false;
    let mut list_item_start = false;
    let mut inline_base = None;
    for (event, range) in parse(source) {
        // markdown-it reports a hidden paragraph in each tight list item.
        // pulldown passes the inline text directly under the item.
        if list_item_start
            && matches!(
                &event,
                Event::Text(_)
                    | Event::Code(_)
                    | Event::InlineHtml(_)
                    | Event::Start(
                        Tag::Strong
                            | Tag::Emphasis
                            | Tag::Strikethrough
                            | Tag::Image { .. }
                            | Tag::Link { .. }
                    )
            )
        {
            html.size.blocks += 1;
            html.size.depth = html.size.depth.max(depth + 1 + html.stack.len());
            inline_base = Some(depth);
        }
        list_item_start = matches!(&event, Event::Start(Tag::Item));
        match event {
            Event::Start(ref tag) => {
                match tag {
                    // markdown-it normalizes line endings in block HTML.
                    // If the normalized token cannot be found verbatim in
                    // the source, display the original source literally.
                    Tag::HtmlBlock if source[range.clone()].contains('\r') => {
                        normalized_html = true;
                    }
                    Tag::Paragraph
                    | Tag::Heading { .. }
                    | Tag::BlockQuote(_)
                    | Tag::Item
                    | Tag::List(_)
                    | Tag::Table(_) => html.size.blocks += 1,
                    Tag::TableHead | Tag::TableRow => {
                        columns = 0;
                        html.size.blocks += 1;
                    }
                    Tag::TableCell => {
                        columns += 1;
                        html.size.columns = html.size.columns.max(columns);
                    }
                    Tag::Image {
                        dest_url, title, ..
                    } => {
                        if _url_allowed(dest_url, true) {
                            html.size.media += 1
                        }
                        html.size.text += title.len();
                    }
                    Tag::CodeBlock(_) => {
                        code = true;
                        html.size.blocks += 1;
                        if range.start >= scan {
                            parts.push_str(&_escape_action_tags(&source[scan..range.start]));
                            parts.push_str(&source[range.clone()]);
                            scan = range.end;
                        }
                    }
                    _ => (),
                }
                depth += 1;
                if matches!(tag, Tag::Paragraph | Tag::Heading { .. } | Tag::TableCell) {
                    // Inline children have a fresh token level beginning at
                    // zero, not the level of their enclosing Markdown block.
                    html.size.depth = html.size.depth.max(depth + html.stack.len());
                    inline_base = Some(depth);
                }
            }
            Event::End(tag) => {
                if matches!(
                    tag,
                    TagEnd::Paragraph | TagEnd::Heading(_) | TagEnd::TableCell | TagEnd::Item
                ) {
                    inline_base = None;
                }
                depth = depth.saturating_sub(1);
                if tag == TagEnd::CodeBlock {
                    code = false;
                }
            }
            Event::Rule => html.size.blocks += 1,
            Event::Html(_) | Event::InlineHtml(_) => {
                if range.start < scan {
                    continue;
                }
                parts.push_str(&_escape_action_tags(&source[scan..range.start]));
                html.feed(&source[range.clone()]);
                parts.push_str(&html.parts);
                html.parts.clear();
                scan = range.end;
                continue;
            }
            Event::Text(text) => html.size.text += text.len(),
            Event::Code(text) => {
                html.size.text += text.len();
                if range.start >= scan {
                    parts.push_str(&_escape_action_tags(&source[scan..range.start]));
                    parts.push_str(&source[range.clone()]);
                    scan = range.end;
                }
            }
            _ => (),
        }
        html.size.depth = html
            .size
            .depth
            .max(depth.saturating_sub(inline_base.unwrap_or(usize::from(code))) + html.stack.len());
    }
    parts.push_str(&_escape_action_tags(&source[scan..]));
    parts.push_str(&html.finish());
    if draft && !html.complete {
        parts.clear();
    } else if normalized_html {
        return (
            format!("<pre>{}</pre>\n\n", escape_html(source)),
            Size::literal(source),
        );
    }
    (parts, html.size)
}
fn _table_sections(source: &str) -> Vec<String> {
    let mut lines = source.split_inclusive('\n');
    let header = lines.by_ref().take(2).collect::<String>();
    let rows = lines.collect::<Vec<_>>();
    if rows.len() < 2 {
        return vec![];
    }
    let mut fragments = vec![];
    let mut part = header.clone();
    let mut count = 0;
    for row in rows {
        if row.trim().is_empty() {
            continue;
        }
        if header.len() + row.len() > RICH_TEXT_LIMIT {
            return vec![];
        }
        if count > 0 && (part.len() + row.len() > RICH_TEXT_LIMIT || count >= RICH_BLOCK_LIMIT - 2)
        {
            fragments.push(format!("{}\n\n", part.trim_end()));
            part = header.clone();
            count = 0;
        }
        part.push_str(row);
        count += 1;
    }
    fragments.push(format!("{}\n\n", part.trim_end()));
    fragments
}
fn _draft_tail(text: &str) -> bool {
    if text.ends_with("\n\n") {
        return false;
    }
    let last = text.trim_end().lines().last().unwrap_or_default();
    match parse(text).next().map(|(event, _)| event) {
        Some(Event::Start(Tag::CodeBlock(CodeBlockKind::Fenced(_)))) => {
            let lines = text.trim_start().lines().next().unwrap_or_default();
            let marker = lines.chars().next().unwrap_or('\u{60}');
            let n = lines.chars().take_while(|c| *c == marker).count();
            return text.lines().count() == 1
                || !last.trim().trim_end_matches(marker).is_empty()
                || last.trim().len() < n;
        }
        Some(Event::Start(Tag::Table(_))) => return !last.ends_with('|'),
        _ => (),
    }
    ["\u{60}", "$", "$$", "**", "||"]
        .iter()
        .any(|m| text.matches(m).count() % 2 == 1)
        || text.matches('[').count() > text.matches(']').count()
        || text.matches("](").count() > text.matches(')').count()
}
fn boundaries(text: &str) -> Vec<usize> {
    let mut starts = BTreeSet::from([0, text.len()]);
    let mut depth = 0usize;
    for (event, range) in parse(text) {
        if depth == 0 && matches!(event, Event::Start(_) | Event::Rule) {
            starts.insert(text[..range.start].rfind('\n').map_or(0, |i| i + 1));
        }
        match event {
            Event::Start(_) => depth += 1,
            Event::End(_) => depth = depth.saturating_sub(1),
            _ => (),
        }
    }
    let starts = starts.into_iter().collect::<Vec<_>>();
    let mut result = vec![0];
    let mut balance = RichHtml::default();
    let mut math_open = false;
    for pair in starts.windows(2) {
        let section = &text[pair[0]..pair[1]];
        let mut code = false;
        for (event, range) in parse(section) {
            match event {
                Event::Start(Tag::CodeBlock(_)) => code = true,
                Event::End(TagEnd::CodeBlock) => code = false,
                Event::Html(_) | Event::InlineHtml(_) => balance.feed(&section[range]),
                Event::Text(value) if !code && value.matches("$$").count() % 2 == 1 => {
                    math_open = !math_open
                }
                _ => (),
            }
        }
        balance.parts.clear();
        if (balance.stack.is_empty() && !math_open) || pair[1] == text.len() {
            result.push(pair[1]);
        }
    }
    result
}
fn markdown(text: String) -> Value {
    json!({"markdown":text,"skip_entity_detection":true})
}
pub fn rich_answer(text: &str, draft: bool) -> (Vec<Value>, bool) {
    if trim_whitespace(text).is_empty() {
        return (vec![], false);
    }
    let mut pages = vec![];
    let mut parts = String::new();
    let mut size = Size::default();
    let mut needs_source = false;
    for pair in boundaries(text).windows(2) {
        let source = &text[pair[0]..pair[1]];
        let (safe, measured) = _safe_markdown(source, draft);
        let table = matches!(parse(source).next(), Some((Event::Start(Tag::Table(_)), _)));
        let mut fragments = vec![];
        if draft
            && (safe.is_empty()
                || measured.media > 0
                || (pair[1] == text.len() && _draft_tail(source)))
        {
            let literal = escape_html(source).replace('\n', "<br>");
            fragments.push((format!("<p>{literal}</p>\n\n"), Size::literal(source)));
        } else if !draft && !measured.fits() && table {
            fragments = _table_sections(source)
                .into_iter()
                .map(|section| _safe_markdown(&section, false))
                .collect();
        }
        if fragments.is_empty() {
            fragments.push((safe, measured));
        }
        if table && fragments.len() > 1 && !parts.is_empty() {
            pages.push(markdown(std::mem::take(&mut parts)));
            size = Size::default();
        }
        for (index, (safe, measured)) in fragments.into_iter().enumerate() {
            if !measured.fits() {
                needs_source = true;
                continue;
            }
            if !parts.is_empty() && (index > 0 || !(size + measured).fits()) {
                if draft {
                    return (vec![markdown(parts)], needs_source);
                }
                pages.push(markdown(std::mem::take(&mut parts)));
                size = Size::default();
            }
            parts.push_str(&safe);
            size = size + measured;
        }
        if draft && (needs_source || parts.is_empty()) {
            break;
        }
    }
    if !trim_whitespace(&parts).is_empty() {
        pages.push(markdown(parts));
    }
    if pages.len() > 1
        && ["[^", "](#", "href=\"#"]
            .iter()
            .any(|marker| text.contains(marker))
    {
        needs_source = true;
    }
    if draft && pages.is_empty() {
        let end = text.floor_char_boundary((RICH_TEXT_LIMIT - "…".len()).min(text.len()));
        let literal = escape_html(&text[..end]).replace('\n', "<br>");
        pages.push(json!({"html":format!("<p>{literal}…</p>"),"skip_entity_detection":true}));
    }
    (pages, needs_source)
}
pub fn _adapt_rich_response(value: &mut Value) {
    match value {
        Value::Object(object) => {
            if object.get("type").is_some_and(|v| v == "ton_address")
                && object.contains_key("address")
            {
                object.insert("type".into(), "code".into());
            }
            if object
                .get("type")
                .is_some_and(|v| v == "expandable_blockquote")
                && object.contains_key("blocks")
                && !object.contains_key("text")
            {
                object.insert("text".into(), "".into());
            }
            for child in object.values_mut() {
                _adapt_rich_response(child);
            }
        }
        Value::Array(values) => {
            for child in values {
                _adapt_rich_response(child);
            }
        }
        _ => (),
    }
}
pub fn telegram_json(data: &str) -> Result<Value, serde_json::Error> {
    let mut payload = serde_json::from_str(data)?;
    if data.contains("\"expandable_blockquote\"") || data.contains("\"ton_address\"") {
        _adapt_rich_response(&mut payload);
    }
    Ok(payload)
}

#[cfg(test)]
mod format_parity {
    use super::*;
    #[test]
    fn telegram_omits_only_standalone_infographics() {
        let block = "```necli-ui\n<Text>hidden</Text>\n```";
        let source = format!("intro\n\n{block}\n{block}\n\nend");
        assert_eq!(
            Answer::from_model(&source, false).unwrap().text,
            "intro\n\nend"
        );
        assert_eq!(Answer::from_model(block, false), None);
        assert_eq!(without_infographics("intro\n```necli-ui\n<Text>"), "intro");
        let literal = format!("`necli-ui`\n\n````md\n{block}\n````\n\n```jsx\n<Text/>\n```");
        assert_eq!(without_infographics(&literal), literal);
    }

    #[test]
    fn text_comparisons_are_not_closing_tags() {
        for draft in [false, true] {
            let (pages, src) = rich_answer("<p>1 < 4</p>", draft);
            assert!(!src);
            assert_eq!(pages[0]["markdown"], "<p>1 &lt; 4</p>");
            let (pages, src) = rich_answer("<p>A\r\nB</p>", draft);
            assert!(!src);
            assert_eq!(
                pages[0]["markdown"],
                "<pre>&lt;p&gt;A\r\nB&lt;/p&gt;</pre>\n\n"
            );
        }
        assert_eq!(rich_answer("\u{1c}\u{1f}", false), (vec![], false));
    }
    #[test]
    fn tight_list_and_embedded_html_respect_independent_limits() {
        for n in [249, 250] {
            let (pages, need) = rich_answer(&"- a\n".repeat(n), false);
            assert_eq!(
                (pages.len(), need),
                if n == 249 { (1, false) } else { (0, true) }
            );
        }
        for n in [16, 17] {
            let text = format!("{}x{}", "<b>".repeat(n), "</b>".repeat(n));
            let (pages, need) = rich_answer(&text, false);
            assert_eq!(
                (pages.len(), need),
                if n == 16 { (1, false) } else { (0, true) }
            );
        }
    }
}
