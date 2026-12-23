use super::{engines, providers};
use crate::application::tools::web_search::{Source, WebSearchConfig};
use indexmap::IndexMap;
use parking_lot::Mutex;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    sync::LazyLock,
    time::{Duration, Instant},
};
use url::Url;

type Cache = IndexMap<([u8; 32], String, usize), (Instant, Vec<Value>)>;
static CACHE: LazyLock<Mutex<Cache>> = LazyLock::new(Default::default);

fn collect(
    config: &WebSearchConfig,
    limit: usize,
    fetch: impl Fn(Source, Duration) -> Result<Vec<Value>, String>,
) -> Result<Vec<Value>, String> {
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut hits = IndexMap::new();
    let mut errors = vec![];
    let mut empty = false;
    for source in config.order {
        if source == Source::Tavily && config.tavily_key.is_empty() {
            continue;
        }
        let Some(left) = deadline.checked_duration_since(Instant::now()) else {
            errors.push("deadline exceeded".to_owned());
            break;
        };
        match fetch(source, left.min(Duration::from_secs(8))) {
            Ok(rows) => {
                empty |= rows.is_empty();
                for row in rows {
                    let Ok(mut url) = Url::parse(row["href"].as_str().unwrap_or_default()) else {
                        continue;
                    };
                    url.set_fragment(None);
                    hits.entry(url).or_insert(row);
                    if hits.len() == limit {
                        return Ok(hits.into_values().collect());
                    }
                }
            }
            Err(error) => errors.push(error),
        }
    }
    if hits.is_empty() && !empty {
        return Err(errors.join(". "));
    }
    Ok(hits.into_values().collect())
}

pub(super) fn search(
    config: &WebSearchConfig,
    query: &str,
    limit: usize,
) -> Result<Vec<Value>, String> {
    let mut hash = Sha256::new();
    hash.update(config.order.map(|s| s as u8));
    hash.update(config.exa_key.len().to_le_bytes());
    hash.update(&config.exa_key);
    hash.update(&config.tavily_key);
    let key = (hash.finalize().into(), query.to_owned(), limit);
    if let Some((_, rows)) = CACHE
        .lock()
        .get(&key)
        .filter(|(at, _)| at.elapsed() < Duration::from_secs(180))
    {
        return Ok(rows.clone());
    }
    let rows = collect(config, limit, |source, timeout| match source {
        Source::Exa => providers::exa(
            "https://mcp.exa.ai/mcp",
            query,
            limit,
            &config.exa_key,
            timeout,
        )
        .map_err(|e| format!("Exa: {e}")),
        Source::Tavily => providers::tavily(
            "https://api.tavily.com/search",
            query,
            limit,
            &config.tavily_key,
            timeout,
        )
        .map_err(|e| format!("Tavily: {e}")),
        Source::Parser => engines::search(query, limit, Instant::now() + timeout),
    })?;
    if rows.len() == limit {
        let mut cache = CACHE.lock();
        cache.shift_remove(&key);
        if cache.len() >= 64 {
            cache.shift_remove_index(0);
        }
        cache.insert(key, (Instant::now(), rows.clone()));
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::cell::RefCell;
    use Source::{Exa, Parser, Tavily};

    #[test]
    fn skips_keyless_tavily_and_stops_after_enough_unique_links() {
        let mut config = WebSearchConfig::default();
        let calls = RefCell::new(Vec::new());
        let a = json!({"href":"https://a.org/"});
        let b = json!({"href":"https://b.org/"});
        let run = |cfg: &WebSearchConfig, limit| {
            collect(cfg, limit, |s, _| {
                calls.borrow_mut().push(s);
                match s {
                    Exa => Ok(vec![a.clone()]),
                    Tavily => Err("offline".into()),
                    Parser => Ok(vec![json!({"href":"https://a.org/#a"}), b.clone()]),
                }
            })
            .unwrap()
        };
        assert_eq!(run(&config, 1), [a.clone()]);
        assert_eq!(calls.take(), [Exa]);
        assert_eq!(run(&config, 2), [a.clone(), b.clone()]);
        assert_eq!(calls.take(), [Exa, Parser]);
        config.tavily_key = "test".into();
        config.order = [Tavily, Parser, Exa];
        assert_eq!(run(&config, 1), [json!({"href":"https://a.org/#a"})]);
        assert_eq!(calls.take(), [Tavily, Parser]);
    }
}
