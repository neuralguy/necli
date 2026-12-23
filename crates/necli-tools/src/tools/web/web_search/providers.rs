use crate::infrastructure::tools::mcp_client::{call_http_tool, RuntimeLoop};
use serde_json::{json, Value};
use std::{sync::LazyLock, time::Duration};
use url::Url;

static MCP: LazyLock<RuntimeLoop> = LazyLock::new(|| RuntimeLoop::new("web-exa"));

fn hit(title: &str, href: &str, body: &str) -> Option<Value> {
    let url = Url::parse(href.trim()).ok()?;
    if !matches!(url.scheme(), "http" | "https") || !url.has_host() {
        return None;
    }
    let title = if title.trim().is_empty() {
        url.host_str()?
    } else {
        title.trim()
    };
    let snippet = body
        .chars()
        .take(1200)
        .collect::<String>()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    Some(json!({"title":title,"href":url.as_str(),"body":snippet}))
}

fn results(items: &[Value]) -> Result<Vec<Value>, String> {
    let rows: Vec<_> = items
        .iter()
        .filter_map(|item| {
            let highlights = item["highlights"]
                .as_array()
                .map(|lines| {
                    lines
                        .iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<_>>()
                        .join(" ")
                })
                .unwrap_or_default();
            let body = item["content"]
                .as_str()
                .or_else(|| item["text"].as_str())
                .unwrap_or(&highlights);
            hit(
                item["title"].as_str().unwrap_or_default(),
                item["url"].as_str()?,
                body,
            )
        })
        .collect();
    if rows.is_empty() && !items.is_empty() {
        return Err("invalid links".into());
    }
    Ok(rows)
}

fn exa_response(reply: Value) -> Result<Vec<Value>, String> {
    if reply["isError"] == true {
        return Err("MCP tool error".into());
    }
    if let Some(items) = reply["structuredContent"]["results"].as_array() {
        return results(items);
    }
    let mut rows = vec![];
    for block in reply["content"].as_array().ok_or("missing MCP content")? {
        let Some(text) = block["text"].as_str() else {
            continue;
        };
        if text.starts_with("No search results found.") {
            return Ok(vec![]);
        }
        let mut title = "";
        let mut url = "";
        let mut snippet = String::new();
        for line in text.lines().chain(["Title: "]) {
            if let Some(next) = line.strip_prefix("Title: ") {
                if let Some(row) = hit(title, url, &snippet) {
                    rows.push(row);
                }
                title = next;
                url = "";
                snippet.clear();
            } else if let Some(link) = line.strip_prefix("URL: ") {
                url = link;
            } else if !url.is_empty()
                && !line.starts_with("Published:")
                && !line.starts_with("Author:")
                && line != "---"
            {
                snippet.push_str(
                    line.trim_start_matches("Highlights:")
                        .trim_start_matches("Text:"),
                );
                snippet.push(' ');
            }
        }
    }
    if rows.is_empty() {
        return Err("unknown MCP search response".into());
    }
    Ok(rows)
}

pub(super) fn exa(
    endpoint: &str,
    query: &str,
    limit: usize,
    key: &str,
    timeout: Duration,
) -> Result<Vec<Value>, String> {
    let headers = if key.is_empty() {
        json!({})
    } else {
        json!({"x-api-key":key})
    };
    let args = json!({"query":query,"numResults":limit});
    let endpoint = endpoint.to_owned();
    let reply = MCP
        ._submit(
            async move { call_http_tool(&endpoint, headers, "web_search_exa", args).await },
            timeout.as_secs_f64(),
        )
        .map_err(|_| "MCP request failed")?;
    exa_response(reply)
}

pub(super) fn tavily(
    endpoint: &str,
    query: &str,
    limit: usize,
    key: &str,
    timeout: Duration,
) -> Result<Vec<Value>, String> {
    let reply: Value = super::engines::CLIENT
        .as_ref()
        .map_err(Clone::clone)?
        .post(endpoint)
        .bearer_auth(key)
        .timeout(timeout)
        .json(&json!({"query":query,"max_results":limit}))
        .send()
        .and_then(|r| r.error_for_status())
        .and_then(|r| r.json())
        .map_err(|e| e.without_url().to_string())?;
    results(reply["results"].as_array().ok_or("missing results")?)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        io::{BufRead, BufReader, Read, Write},
        net::TcpListener,
        thread,
    };

    #[test]
    fn providers_send_keys_only_to_their_own_endpoint_and_parse_sse() {
        let server = TcpListener::bind("127.0.0.1:0").unwrap();
        let endpoint = format!("http://{}", server.local_addr().unwrap());
        let worker = thread::spawn(move || {
            for i in 0..7 {
                let (mut stream, _) = server.accept().unwrap();
                let mut reader = BufReader::new(&stream);
                let mut headers = String::new();
                loop {
                    let mut line = String::new();
                    assert_ne!(reader.read_line(&mut line).unwrap(), 0);
                    if line == "\r\n" {
                        break;
                    }
                    headers.push_str(&line.to_lowercase());
                }
                let header =
                    |prefix: &str| headers.lines().find_map(|line| line.strip_prefix(prefix));
                let mut data = vec![0; header("content-length: ").unwrap().parse().unwrap()];
                reader.read_exact(&mut data).unwrap();
                let body: Value = serde_json::from_slice(&data).unwrap();
                assert_eq!(
                    header("x-api-key: "),
                    (3..6).contains(&i).then_some("exa-test")
                );
                assert_eq!(
                    header("authorization: "),
                    (i == 6).then_some("bearer tavily-test")
                );
                let (kind, payload) = match i {
                    0 | 3 => {
                        assert_eq!(body["method"], "initialize");
                        ("application/json",json!({"jsonrpc":"2.0","id":body["id"],"result":{"protocolVersion":"2025-03-26"}}).to_string())
                    }
                    1 | 4 => {
                        assert_eq!(body["method"], "notifications/initialized");
                        ("application/json", String::new())
                    }
                    2 | 5 => {
                        assert_eq!(body["method"], "tools/call");
                        assert_eq!(
                            body["params"],
                            json!({"name":"web_search_exa","arguments":{"query":"topic","numResults":1}})
                        );
                        let result = json!({"content":[{"type":"text","text":"Title: Test\nURL: https://example.org/\nPublished: N/A\nAuthor: N/A\nHighlights:\nSummary"}]});
                        (
                            "text/event-stream",
                            format!(
                                "data: {}\r\n\r\n",
                                json!({"jsonrpc":"2.0","id":body["id"],"result":result})
                            ),
                        )
                    }
                    _ => {
                        assert_eq!(body, json!({"query":"topic","max_results":1}));
                        ("application/json",json!({"results":[{"title":"Test","url":"https://example.org/","content":"Summary"}]}).to_string())
                    }
                };
                write!(stream,"HTTP/1.1 200 OK\r\nContent-Type: {kind}\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{payload}",payload.len()).unwrap();
            }
        });
        let expected = vec![json!({"title":"Test","href":"https://example.org/","body":"Summary"})];
        for key in ["", "exa-test"] {
            assert_eq!(
                exa(&endpoint, "topic", 1, key, Duration::from_secs(5)).unwrap(),
                expected
            );
        }
        assert_eq!(
            tavily(&endpoint, "topic", 1, "tavily-test", Duration::from_secs(5)).unwrap(),
            expected
        );
        worker.join().unwrap();
    }

    #[test]
    fn structured_exa_results_and_tool_errors_are_distinct() {
        let reply = json!({"structuredContent":{"results":[{"url":"https://example.com","title":"Example","highlights":["one","two"]}]}});
        assert_eq!(
            exa_response(reply).unwrap(),
            vec![json!({"title":"Example","href":"https://example.com/","body":"one two"})]
        );
        assert_eq!(
            exa_response(json!({"isError":true})).unwrap_err(),
            "MCP tool error"
        );
    }
}
