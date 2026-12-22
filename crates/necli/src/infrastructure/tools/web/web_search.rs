mod engines;
mod providers;
mod routing;
use crate::application::tools::web_search::WebSearchConfig;

use crate::core::models::{
    effects::ResourceEffect,
    permission::{PermissionRequest, RiskAssessment},
    tools::{ToolCall, ToolResult},
};
use scraper::{ElementRef, Html, Selector};
use serde_json::{json, Value};

fn text(node: ElementRef<'_>) -> String {
    node.text()
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}
fn result_url(href: &str) -> String {
    let url = if href.starts_with("//") {
        format!("https:{href}")
    } else {
        href.into()
    };
    if let Ok(parsed) = url::Url::parse(&url) {
        if parsed
            .host_str()
            .is_some_and(|host| host == "duckduckgo.com" || host.ends_with(".duckduckgo.com"))
        {
            if let Some((_, target)) = parsed.query_pairs().find(|(k, _)| k == "uddg") {
                return target.into_owned();
            }
        }
    }
    url
}
fn parse_results(html: &str, max_results: usize) -> Vec<Value> {
    let tree = Html::parse_document(html);
    let list = Selector::parse(".result").unwrap();
    let link = Selector::parse("a.result__a").unwrap();
    let snippet = Selector::parse(".result__snippet").unwrap();
    tree.select(&list)
        .filter(|row| !row.value().classes().any(|name| name == "result--ad"))
        .filter_map(|row| {
            let anchor = row.select(&link).next()?;
            let href = result_url(anchor.attr("href")?);
            let body = row.select(&snippet).next().map(text).unwrap_or_default();
            Some(json!({"title": text(anchor), "href": href, "body": body}))
        })
        .take(max_results)
        .collect()
}
fn queries(call: &ToolCall) -> Vec<String> {
    call.args
        .get("queries")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
pub fn execute_web_search(call: &ToolCall) -> ToolResult {
    configured_search(call, &WebSearchConfig::default())
}

pub(crate) fn configured_search(call: &ToolCall, config: &WebSearchConfig) -> ToolResult {
    execute_web_search_with(call, |q, n| routing::search(config, q, n))
}
pub fn execute_web_search_with(
    call: &ToolCall,
    search: impl Fn(&str, usize) -> Result<Vec<Value>, String>,
) -> ToolResult {
    let queries = queries(call)
        .into_iter()
        .map(|s| s.trim().to_owned())
        .collect::<Vec<_>>();
    let max_results = call
        .args
        .get("max_results")
        .and_then(Value::as_u64)
        .unwrap_or(5) as usize;
    let mut all_lines = Vec::new();
    let mut headers = Vec::new();
    let mut structured_results = Vec::new();
    let mut failures = 0;
    for (qidx, query) in queries.iter().enumerate() {
        headers.push(all_lines.len());
        all_lines.push(format!("Query {}: {query}", qidx + 1));
        match search(query, max_results) {
            Err(e) => {
                failures += 1;
                log::warn!("web_search failed | query={query:?} error={e}");
                all_lines.push(format!("Search failed: {e}"));
            }
            Ok(results) if results.is_empty() => all_lines.push("No results found.".into()),
            Ok(results) => {
                for (index, r) in results.into_iter().enumerate() {
                    let title = r["title"].as_str().unwrap_or_default();
                    let result_url = r
                        .get("href")
                        .or_else(|| r.get("link"))
                        .and_then(Value::as_str)
                        .unwrap_or_default();
                    let snippet = r["body"].as_str().unwrap_or_default();
                    all_lines.push(format!("{}. Title - {title}", index + 1));
                    all_lines.push(format!("   Link - {result_url}"));
                    all_lines.push(format!("   Content - {snippet}"));
                    structured_results.push(
                        json!({"query":query,"title":title,"url":result_url,"snippet":snippet}),
                    );
                }
            }
        }
        all_lines.push(String::new());
    }
    let output = all_lines.join("\n").trim().to_owned();
    for (index, header) in headers.into_iter().enumerate() {
        all_lines[header] = format!("Query {}:", index + 1);
    }
    let failed = failures > 0 && failures == queries.len();
    ToolResult {
        name: "web_search".into(),
        status: if failed { "error" } else { "ok" }.into(),
        exit_code: i64::from(failed),
        output,
        model_output: Some(all_lines.join("\n").trim().to_owned()),
        command: format!("web_search [{}]", queries.join(", ")),
        result_kind: "search_results".into(),
        data: json!({"results":structured_results,"matches":structured_results.len()})
            .as_object()
            .unwrap()
            .clone(),
        effects: vec![ResourceEffect {
            kind: "network_read".into(),
            resource: queries.join(", "),
            ..Default::default()
        }],
        ..Default::default()
    }
}
pub fn assess_permission(call: &ToolCall) -> PermissionRequest {
    PermissionRequest {
        risk: RiskAssessment {
            level: "read_only".into(),
            facts: vec!["Searches public web indexes".into()],
        },
        operation: "web_search".into(),
        resources: queries(call),
        ..Default::default()
    }
}

use crate::{
    core::models::tools::ToolDescriptor,
    infrastructure::tools::runtime::catalog::{RegisteredTool, ToolHandler},
};
pub static TOOL: std::sync::LazyLock<RegisteredTool> = std::sync::LazyLock::new(|| {
    let descriptor = ToolDescriptor {
        name: "web_search".into(),
        description: "Search the web".into(),
        input_schema: serde_json::from_str(
            r###"{
  "type": "object",
  "properties": {
    "queries": {
      "type": "array",
      "items": {
        "type": "string"
      },
      "minItems": 1,
      "maxItems": 5,
      "description": "Search queries"
    },
    "max_results": {
      "type": "integer",
      "minimum": 1,
      "maximum": 20,
      "description": "Max results per query",
      "default": 5
    }
  },
  "required": [
    "queries"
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
    "scout",
    "verify"
  ]
}"###,
        )
        .expect("Invalid built-in policy"),
        category: "network".into(),
        result_kind: "search_results".into(),
        ..Default::default()
    };
    RegisteredTool::new(
        descriptor,
        ToolHandler::plain(execute_web_search),
        assess_permission,
    )
});

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unavailable_search_fails_the_tool() {
        let mut call = ToolCall::new("web_search");
        call.args.insert("queries".into(), json!(["topic"]));
        let result = execute_web_search_with(&call, |_, _| Err("unavailable".into()));
        assert_eq!(result.status, "error");
        assert_eq!(result.exit_code, 1);
        assert_eq!(result.output, "Query 1: topic\nSearch failed: unavailable");
        assert_eq!(
            result.model_output.as_deref(),
            Some("Query 1:\nSearch failed: unavailable")
        );
    }

    #[test]
    fn search_redirect_and_individual_failures() {
        let html = r#"<div class='result'><a class='result__a' href='//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.test%2Fx'>The <b>title</b></a><p class='result__snippet'>Summary.</p></div>"#;
        let call = ToolCall {
            args: json!({"queries":[" topic ","failure","empty"]})
                .as_object()
                .unwrap()
                .clone(),
            ..ToolCall::new("web_search")
        };
        let result = execute_web_search_with(&call, |q, n| match q {
            "topic" => Ok(parse_results(html, n)),
            "failure" => Err("oops".into()),
            _ => Ok(vec![]),
        });
        assert_eq!(result.data["matches"], 1);
        assert_eq!(result.data["results"][0]["url"], "https://example.test/x");
        assert_eq!(result.output,"Query 1: topic\n1. Title - The title\n   Link - https://example.test/x\n   Content - Summary.\n\nQuery 2: failure\nSearch failed: oops\n\nQuery 3: empty\nNo results found.");
    }
}
