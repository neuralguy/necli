//! Network page retrieval, cache and readable-content rendering.
use crate::core::models::{
    effects::ResourceEffect,
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolCall, ToolResult},
};
use indexmap::IndexMap;
use parking_lot::Mutex;
use regex::Regex;
use scraper::{ElementRef, Html, Selector};
use serde_json::{json, Value};
use std::{
    sync::LazyLock,
    thread,
    time::{Duration, SystemTime},
};

const _MAX_RETRIES: u64 = 2;
pub type Page = (Option<String>, Option<String>);
type FetchCache = IndexMap<String, (SystemTime, Page)>;
static FETCH_CACHE: LazyLock<Mutex<FetchCache>> = LazyLock::new(Default::default);
fn _cache_get(url: &str) -> Option<Page> {
    let mut cache = FETCH_CACHE.lock();
    let (ts, payload) = cache.shift_remove(url)?;
    if ts.elapsed().unwrap_or_default() > Duration::from_secs(3600) {
        return None;
    }
    cache.insert(url.into(), (ts, payload.clone()));
    Some(payload)
}
fn _cache_put(url: &str, payload: Page) {
    let mut cache = FETCH_CACHE.lock();
    cache.shift_remove(url);
    cache.insert(url.to_owned(), (SystemTime::now(), payload));
    while cache.len() > 100 {
        cache.shift_remove_index(0);
    }
}
fn download(url: &str) -> Result<Option<String>, String> {
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(30))
        .user_agent("necli")
        .build()
        .map_err(|e| e.to_string())?;
    let response = client.get(url).send().map_err(|e| e.to_string())?;
    if !response.status().is_success() {
        return Ok(None);
    }
    let content_type = response
        .headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default();
    let encoding = content_type.split(';').skip(1).find_map(|part| {
        let (key, value) = part.split_once('=')?;
        if !key.trim().eq_ignore_ascii_case("charset") {
            return None;
        }
        encoding_rs::Encoding::for_label(value.trim().trim_matches('"').as_bytes())
    });
    let bytes = response.bytes().map_err(|e| e.to_string())?;
    if bytes.is_empty() {
        return Ok(None);
    }
    let decoder = encoding.unwrap_or(encoding_rs::UTF_8);
    Ok(Some(decoder.decode(&bytes).0.into_owned()))
}
fn _fetch_with_retry(url: &str) -> Result<Option<String>, String> {
    for attempt in 0.._MAX_RETRIES {
        if let Ok(value) = download(url) {
            return Ok(value);
        }
        thread::sleep(Duration::from_secs(attempt + 1));
    }
    download(url)
}
fn _fetch_raw_html(url: &str) -> Option<String> {
    let key = format!("raw::{url}");
    if let Some((_, cached)) = _cache_get(&key) {
        log::debug!("web_fetch raw cache hit | url={url:?}");
        return cached;
    }
    match _fetch_with_retry(url) {
        Ok(downloaded) => {
            if downloaded.as_ref().is_some_and(|s| !s.is_empty()) {
                _cache_put(&key, (None, downloaded.clone()));
            }
            downloaded
        }
        Err(e) => {
            log::warn!("web_fetch raw fetch failed | url={url:?} error={e}");
            Some(format!("[raw fetch error: {e}]"))
        }
    }
}
static HTML_TITLE_PATTERN: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?is)<title[^>]*>(.*?)</title>").unwrap());
pub fn _page_title(html: &str) -> Option<String> {
    let title = HTML_TITLE_PATTERN.captures(html)?[1]
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    (!title.is_empty()).then_some(title)
}
/// Use an HTML5 tree to preserve article text, links' displayed text and tables
/// while excluding navigation and script data.
fn extract(html: &str) -> Option<String> {
    fn walk(node: ElementRef<'_>, text: &mut String) {
        let tag = node.value().name();
        if matches!(
            tag,
            "head"
                | "nav"
                | "header"
                | "footer"
                | "aside"
                | "script"
                | "style"
                | "noscript"
                | "iframe"
                | "form"
                | "template"
                | "svg"
                | "button"
                | "canvas"
        ) || node.attr("hidden").is_some()
            || node.attr("aria-hidden") == Some("true")
        {
            return;
        }
        let block = matches!(
            tag,
            "div"
                | "p"
                | "h1"
                | "h2"
                | "h3"
                | "h4"
                | "h5"
                | "h6"
                | "br"
                | "blockquote"
                | "ol"
                | "ul"
                | "li"
                | "pre"
                | "section"
                | "article"
                | "dt"
                | "dd"
                | "tr"
                | "figcaption"
        );
        if block {
            text.push('\n');
        }
        if tag == "li" {
            text.push_str("- ");
        }
        if tag == "tr" {
            text.push_str("| ");
        }
        for child in node.children() {
            if let Some(el) = ElementRef::wrap(child) {
                walk(el, text)
            } else if let Some(value) = child.value().as_text() {
                text.push_str(&value.replace(['\r', '\n', '\t'], " "));
            }
        }
        if matches!(tag, "td" | "th") {
            text.push_str(" | ");
        }
        if block {
            text.push('\n');
        }
    }
    let tree = Html::parse_document(html);
    let mut raw = String::new();
    for tag in ["article", "main", "[role=main]", "body"] {
        let selector = Selector::parse(tag).ok()?;
        for element in tree.select(&selector) {
            walk(element, &mut raw)
        }
        if !raw.trim().is_empty() {
            break;
        }
    }
    let text = raw
        .lines()
        .map(|line| line.split_whitespace().collect::<Vec<_>>().join(" "))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n");
    (!text.is_empty()).then_some(text)
}
fn _fetch_page(url: &str) -> Page {
    if let Some(cached) = _cache_get(url) {
        log::debug!("web_fetch cache hit | url={url:?}");
        return cached;
    }
    match _fetch_with_retry(url) {
        Ok(Some(html)) => {
            let payload = (_page_title(&html), extract(&html));
            if payload.1.is_some() {
                _cache_put(url, payload.clone())
            }
            payload
        }
        Ok(None) => (None, None),
        Err(e) => {
            log::warn!("web_fetch fetch failed | url={url:?} error={e}");
            (None, Some(format!("[fetch error: {e}]")))
        }
    }
}
pub fn _fetch_pages(urls: &[String], raw: bool) -> IndexMap<String, Page> {
    let fetch = |url: &str| {
        if raw {
            (None, _fetch_raw_html(url))
        } else {
            _fetch_page(url)
        }
    };
    if urls.len() == 1 {
        return [(urls[0].clone(), fetch(&urls[0]))].into_iter().collect();
    }
    let queue = Mutex::new(urls.iter().enumerate());
    let pages = Mutex::new(vec![Page::default(); urls.len()]);
    thread::scope(|scope| {
        for _ in 0..urls.len().min(8) {
            scope.spawn(|| loop {
                let Some((index, url)) = queue.lock().next() else {
                    break;
                };
                let page = fetch(url);
                pages.lock()[index] = page;
            });
        }
    });
    urls.iter().cloned().zip(pages.into_inner()).collect()
}
fn urls(call: &ToolCall) -> Vec<String> {
    call.args
        .get("urls")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
pub fn execute_web_fetch(call: &ToolCall) -> ToolResult {
    execute_web_fetch_with(call, _fetch_pages)
}
pub fn execute_web_fetch_with(
    call: &ToolCall,
    fetch: impl FnOnce(&[String], bool) -> IndexMap<String, Page>,
) -> ToolResult {
    let urls = urls(call);
    let raw = call
        .args
        .get("raw")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let limit = if raw { 80000 } else { 15000 };
    let fetched = fetch(&urls, raw);
    let mut lines = Vec::new();
    let mut headers = Vec::new();
    for (index, url) in urls.iter().enumerate() {
        headers.push(lines.len());
        lines.push(format!("{}. {url}:", index + 1));
        let payload = fetched.get(url);
        if let Some(title) = payload
            .and_then(|p| p.0.as_deref())
            .filter(|s| !s.is_empty() && !raw)
        {
            lines.push(format!("Title - {title}"));
        }
        if let Some(content) = payload
            .and_then(|p| p.1.as_deref())
            .filter(|s| !s.is_empty())
        {
            lines.push(format!(
                "Content - {}",
                content.chars().take(limit).collect::<String>()
            ));
            let length = content.chars().count();
            if length > limit {
                lines.push(format!("... (truncated, {length} chars total)"));
            }
        } else {
            lines.push("[empty or fetch failed]".into());
        }
        lines.push(String::new());
    }
    let output = lines.join("\n").trim().to_owned();
    for (index, header) in headers.into_iter().enumerate() {
        lines[header] = format!("Page {}:", index + 1);
    }
    ToolResult {
        name: "web_fetch".into(),
        status: "ok".into(),
        output,
        model_output: Some(lines.join("\n").trim().to_owned()),
        command: format!(
            "web_fetch{} [{} url(s)]",
            if raw { " raw" } else { "" },
            urls.len()
        ),
        result_kind: "page".into(),
        data: json!({"urls":urls}).as_object().unwrap().clone(),
        effects: vec![ResourceEffect {
            kind: "network_read".into(),
            resource: urls.join(", "),
            ..Default::default()
        }],
        ..Default::default()
    }
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Downloads public web pages".into()],
        },
        operation: "web_fetch".into(),
        resources: urls(call),
        parameters: json!({"raw":call.args.get("raw").and_then(Value::as_bool).unwrap_or(false)})
            .as_object()
            .unwrap()
            .clone(),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor = ToolDescriptor {
        name: "web_fetch".into(),
        description: "Fetch content from URLs".into(),
        input_schema: serde_json::from_str(
            r###"{
  "type": "object",
  "properties": {
    "urls": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "description": "URLs to fetch"
    },
    "raw": {
      "type": "boolean",
      "description": "Return raw HTML markup instead of extracted text",
      "default": false
    }
  },
  "required": [
    "urls"
  ]
}"###,
        )
        .expect("Invalid built-in input_schema"),
        policy: serde_json::from_str(
            r###"{
  "allowed_modes": [
    "agent",
    "planning",
    "swarm"
  ],
  "scheduling": "parallel_safe",
  "stream_phase": "inline",
  "read_only": true,
  "allowed_roles": [
    "implement",
    "verify"
  ]
}"###,
        )
        .expect("Invalid built-in policy"),
        category: "network".into(),
        result_kind: "page".into(),
        ..Default::default()
    };
    let mut tool = RegisteredTool::new(
        descriptor,
        ToolHandler::plain(execute_web_fetch),
        assess_permission,
    );
    tool.requires_unrestricted_filesystem = true;
    tool
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn page_numbers_preserve_input_order_without_rewriting_content() {
        let call = ToolCall {
            args: json!({"urls":["https://a.test","https://b.test"]})
                .as_object()
                .unwrap()
                .clone(),
            ..Default::default()
        };
        let result = execute_web_fetch_with(&call, |urls, _| {
            IndexMap::from([(urls[1].clone(), (None, Some(urls[0].clone())))])
        });
        assert_eq!(
            result.model_output.as_deref(),
            Some("Page 1:\n[empty or fetch failed]\n\nPage 2:\nContent - https://a.test")
        );
    }

    #[test]
    fn article_title_cache_and_tables() {
        let html="<title class='a'> Text\n  title  </title><body>navigation<article><p>Read <a href='a'>me</a>.</p><script>hidden</script><table><tr><td>A</td><td>B</td></tr></table></article></body>";
        assert_eq!(_page_title(html).as_deref(), Some("Text title"));
        assert_eq!(extract(html).as_deref(), Some("Read me.\n| A | B |"));
        _cache_put("cached", (_page_title(html), extract(html)));
        assert_eq!(_fetch_page("cached").0.as_deref(), Some("Text title"));
    }
}
